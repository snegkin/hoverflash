#!/usr/bin/env python3
"""hoverflash — прошивка плат гироскутеров (STM32F103 / GD32F103 / AT32F403) через ST-Link + OpenOCD.

Команды:
  probe            определить МК, защиту, размер флеш-памяти, UID
  backup           сохранить флеш-память (два чтения со сверкой)
  unlock           снять защиту от чтения (СТИРАЕТ ПРОШИВКУ, только STM32/GD32)
  flash FILE.bin   записать прошивку (перед этим резервная копия, после — сверка)
  verify FILE.bin  сравнить флеш-память с файлом

Особенности плат гироскутеров, которые учитывает скрипт:
  * питание держит сам МК (вывод самоподхвата). Пока ядро остановлено (halt), выводы
    сохраняют состояние и плата не выключается; сброс отпускает самоподхват, поэтому
    прошивка идёт без reset, а после записи плату нужно включить кнопкой;
  * openocd (0.12) не умеет флеш AT32, поэтому для AT32 запись идёт напрямую через
    регистры контроллера флеш-памяти (они совместимы с STM32F1);
  * GD32/AT32 имеют другой SWD IDCODE, поэтому проверка CPUTAPID отключена.
"""

import argparse
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

FLASH_BASE = 0x08000000
OPENOCD_BASE = ["-f", "interface/stlink.cfg", "-c", "set CPUTAPID 0", "-f", "target/stm32f1x.cfg"]
DEFAULT_BACKUP_DIR = Path(__file__).resolve().parent / "backups"

# Регистры
CPUID = 0xE000ED00
DBGMCU_IDCODE = 0xE0042000
FLASH_SIZE_REG = 0x1FFFF7E0
UID_REG = 0x1FFFF7E8
FLASH_OBR = 0x4002201C
ROM_PID4 = 0xE00FFFD0
ROM_PID0 = 0xE00FFFE0

STM32F1_DEVIDS = {
    0x412: "low-density", 0x410: "medium-density", 0x414: "high-density",
    0x430: "XL-density", 0x418: "connectivity line",
}


class BoardNotFound(Exception):
    pass


class OpenOCDError(Exception):
    pass


# ----------------------------------------------------------------------------- openocd

def run_openocd(tcl_body: str, speed_khz: int = 1000, timeout: int = 240) -> dict:
    """Выполнить Tcl-скрипт в openocd. Строки вида '@@KEY=VALUE' возвращаются словарём."""
    script = f"adapter speed {speed_khz}\ninit\n{tcl_body}\nexit\n"
    with tempfile.NamedTemporaryFile("w", suffix=".tcl", delete=False) as f:
        f.write(script)
        path = f.name
    try:
        proc = subprocess.run(["openocd", *OPENOCD_BASE, "-f", path],
                              capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        sys.exit("openocd не найден. Установите: sudo apt install openocd")
    except subprocess.TimeoutExpired:
        raise OpenOCDError("openocd не ответил вовремя")
    finally:
        os.unlink(path)
    log = proc.stdout + proc.stderr
    if "init mode failed" in log or "unable to connect to the target" in log:
        raise BoardNotFound(log)
    if re.search(r"Could not open USB|open failed|No ST-Link|LIBUSB_ERROR", log):
        raise OpenOCDError("ST-Link не найден или нет доступа (udev-правила?)\n" + log)
    out = {}
    for line in log.splitlines():
        m = re.match(r"@@(\w+)=(.*)", line.strip())
        if m:
            out[m.group(1)] = m.group(2).strip()
    if "ERROR" in out:
        raise OpenOCDError(out["ERROR"] + "\n--- лог openocd ---\n" + log[-3000:])
    if proc.returncode != 0 and not out:
        raise OpenOCDError("openocd завершился с ошибкой\n" + log[-3000:])
    return out


TCL_HELPERS = r"""
proc r32 {a} { return [read_memory $a 32 1] }
proc try32 {key a} {
  if {[catch {set v [read_memory $a 32 1]}]} { echo "@@$key=ERR" } else { echo [format "@@%s=0x%08x" $key $v] }
}
"""


def tcl_path(p: Path) -> str:
    return "{" + str(p) + "}"


# ----------------------------------------------------------------------------- probe

@dataclass
class Chip:
    family: str          # "stm32f1" | "gd32f1" | "at32f403" | "unknown"
    name: str
    core: str
    dbgmcu: int
    flash_kb: int | None
    rdp: bool | None     # True = защита включена
    uid: str | None
    vendor: str

    def describe(self) -> str:
        fl = f"{self.flash_kb} КБ" if self.flash_kb else "не определён"
        rdp = {True: "ВКЛЮЧЕНА", False: "выключена", None: "неизвестно"}[self.rdp]
        return (f"МК:          {self.name}\n"
                f"Ядро:        {self.core}\n"
                f"Производ.:   {self.vendor} (по ROM-таблице отладки)\n"
                f"DBGMCU ID:   0x{self.dbgmcu:08x}\n"
                f"Флеш:        {fl}\n"
                f"Защита чт.:  {rdp}\n"
                f"UID:         {self.uid or '—'}")


def probe() -> Chip:
    r = run_openocd(TCL_HELPERS + r"""
try32 CPUID 0xE000ED00
try32 DBGMCU 0xE0042000
try32 FSIZE 0x1FFFF7E0
try32 OBR 0x4002201C
try32 UID0 0x1FFFF7E8
try32 UID1 0x1FFFF7EC
try32 UID2 0x1FFFF7F0
try32 PID4 0xE00FFFD0
try32 PID1 0xE00FFFE4
try32 PID2 0xE00FFFE8
""")

    def val(k):
        v = r.get(k, "ERR")
        return None if v == "ERR" else int(v, 16)

    cpuid = val("CPUID") or 0
    part = (cpuid >> 4) & 0xFFF
    core = {0xC23: "Cortex-M3", 0xC24: "Cortex-M4", 0xC20: "Cortex-M0"}.get(part, f"part 0x{part:03x}")
    dbg = val("DBGMCU") or 0

    pid1, pid2, pid4 = val("PID1"), val("PID2"), val("PID4")
    vendor = "неизвестно"
    if pid1 is not None and pid2 is not None and pid4 is not None:
        jep = ((pid1 >> 4) & 0xF) | ((pid2 & 0x7) << 4)
        cont = pid4 & 0xF
        vendor = {(0, 0x20): "STMicroelectronics", (7, 0x51): "GigaDevice"}.get((cont, jep), f"JEP106 {cont}:0x{jep:02x}")

    fsize = val("FSIZE")
    flash_kb = (fsize & 0xFFFF) if fsize not in (None, 0xFFFFFFFF) else None
    obr = val("OBR")
    rdp = None if obr is None else bool(obr & 0x2)
    uids = [val(k) for k in ("UID0", "UID1", "UID2")]
    uid = None if None in uids else "".join(f"{u:08x}" for u in uids)

    if (dbg & 0xFFFF0000) == 0x70050000 and core == "Cortex-M4":
        family, name = "at32f403", f"Artery AT32F403 (PID 0x{dbg:08x})"
    elif core == "Cortex-M3" and (dbg & 0xFFF) in STM32F1_DEVIDS:
        dens = STM32F1_DEVIDS[dbg & 0xFFF]
        if vendor == "GigaDevice":
            family, name = "gd32f1", f"GD32F103 ({dens})"
        else:
            family, name = "stm32f1", f"STM32F103 ({dens}) или совместимый"
    else:
        family, name = "unknown", "неизвестный МК"
    if rdp and flash_kb is None and family in ("stm32f1", "gd32f1") and (dbg & 0xFFF) == 0x414:
        flash_kb = 256  # при защите размер не читается; на платах гироскутеров RCT6 = 256 КБ
    return Chip(family, name, core, dbg, flash_kb, rdp, uid, vendor)


def probe_wait(wait_s: float) -> Chip:
    deadline = time.time() + wait_s
    announced = False
    while True:
        try:
            return probe()
        except BoardNotFound:
            if time.time() >= deadline:
                raise
            if not announced:
                print(f"Жду плату (до {int(wait_s)} с): включите её коротким нажатием кнопки...")
                announced = True
            time.sleep(0.5)


# ----------------------------------------------------------------------------- операции

def dump(path: Path, size: int) -> None:
    run_openocd(f"halt\ndump_image {tcl_path(path)} 0x{FLASH_BASE:08x} 0x{size:x}\nresume\necho @@OK=1\n",
                timeout=600)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def do_backup(chip: Chip, out: Path | None, backup_dir: Path) -> Path:
    if chip.rdp:
        raise SystemExit("Защита от чтения включена — прочитать прошивку невозможно.")
    if not chip.flash_kb:
        raise SystemExit("Размер флеш-памяти не определён.")
    size = chip.flash_kb * 1024
    if out is None:
        backup_dir.mkdir(parents=True, exist_ok=True)
        tag = chip.uid or time.strftime("%Y%m%d-%H%M%S")
        out = backup_dir / f"{chip.family}_{tag}_{chip.flash_kb}k.bin"
    if out.exists():
        print(f"Резервная копия уже есть: {out} (не перезаписываю)")
        return out
    with tempfile.TemporaryDirectory() as td:
        a, b = Path(td) / "a.bin", Path(td) / "b.bin"
        print(f"Читаю флеш ({chip.flash_kb} КБ), первый проход...")
        dump(a, size)
        print("Второй проход...")
        dump(b, size)
        if a.read_bytes() != b.read_bytes():
            raise SystemExit("Два чтения не совпали — проблемы со связью, резервная копия не сохранена.")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(a.read_bytes())
    used = len(out.read_bytes().rstrip(b"\xff"))
    print(f"Сохранено: {out}\n  sha256 {sha256(out)}\n  занято ~{used // 1024} КБ кода")
    return out


def do_verify(chip: Chip, fw: Path) -> bool:
    data = fw.read_bytes()
    with tempfile.TemporaryDirectory() as td:
        rb = Path(td) / "rb.bin"
        dump(rb, len(data))
        ok = rb.read_bytes() == data
    print("Сверка: совпадает" if ok else "Сверка: НЕ СОВПАДАЕТ")
    return ok


AT32_FLASH_TCL = r"""
set KEYR 0x40022004
set STS  0x4002200C
set CTRL 0x40022010
proc wait_bsy {} {
  global STS
  for {set i 0} {$i < 2000} {incr i} {
    if {([r32 $STS] & 1) == 0} { return }
    sleep 5
  }
  echo "@@ERROR=FLASH BSY timeout"; exit
}
halt
mww $KEYR 0x45670123
mww $KEYR 0xCDEF89AB
if {[r32 $CTRL] & 0x80} { echo "@@ERROR=не удалось разблокировать FPEC"; exit }
mww $STS 0x34
mww $CTRL 0x04
mww $CTRL 0x44
wait_bsy
mww $CTRL 0x00
if {[r32 0x08000000] != 0xffffffff} { echo "@@ERROR=флеш не стёрлась"; exit }
echo "@@ERASED=1"
mww $STS 0x34
mww $CTRL 0x01
load_image FWFILE 0x08000000 bin
wait_bsy
set s [r32 $STS]
mww $CTRL 0x80
if {$s & 0x14} { echo [format "@@ERROR=ошибка записи, STS=0x%08x" $s]; exit }
echo "@@WRITTEN=1"
"""

STM32_FLASH_TCL = r"""
halt
flash probe 0
flash write_image erase FWFILE 0x08000000 bin
echo "@@WRITTEN=1"
"""


def do_flash(chip: Chip, fw: Path, args) -> None:
    data = fw.read_bytes()
    if not data:
        raise SystemExit("Файл прошивки пустой.")
    if chip.flash_kb and len(data) > chip.flash_kb * 1024:
        raise SystemExit("Прошивка больше флеш-памяти МК.")
    if chip.family == "unknown":
        raise SystemExit("МК не опознан — прошивка отменена.")
    if chip.rdp:
        raise SystemExit("Включена защита от чтения. Сначала: hoverflash.py unlock "
                         "(сотрёт заводскую прошивку), затем выключите/включите питание платы.")
    if not args.no_backup:
        do_backup(chip, None, args.backup_dir)
    if not args.yes:
        ans = input(f"Записать {fw.name} ({len(data)} байт) в {chip.name}? [y/N] ")
        if ans.strip().lower() not in ("y", "yes", "д", "да"):
            raise SystemExit("Отменено.")
    tcl = (AT32_FLASH_TCL if chip.family == "at32f403" else STM32_FLASH_TCL).replace("FWFILE", tcl_path(fw))
    print("Стираю и записываю (ядро остановлено, питание удерживается)...")
    r = run_openocd(TCL_HELPERS + tcl, timeout=600)
    if r.get("WRITTEN") != "1":
        raise SystemExit("Запись не подтверждена openocd.")
    if not do_verify(chip, fw):
        raise SystemExit("Прошивка записана с ошибками! Повторите запись.")
    try:
        run_openocd("reset run\necho @@OK=1\n", timeout=30)
    except (BoardNotFound, OpenOCDError):
        pass
    print("Готово. МК перезапущен: на платах гироскутера при сбросе самоподхват питания\n"
          "отпускается — если плата выключилась, включите её коротким нажатием кнопки.")


def do_unlock(chip: Chip, args) -> None:
    if chip.family not in ("stm32f1", "gd32f1"):
        raise SystemExit(f"Снятие защиты для {chip.name} не реализовано/не проверено.")
    if chip.rdp is False:
        print("Защита уже выключена, ничего не делаю.")
        return
    if not args.yes:
        ans = input("Снятие защиты БЕЗВОЗВРАТНО сотрёт всю флеш-память (заводскую прошивку). Продолжить? [y/N] ")
        if ans.strip().lower() not in ("y", "yes", "д", "да"):
            raise SystemExit("Отменено.")
    run_openocd("halt\nstm32f1x unlock 0\necho @@OK=1\n", timeout=120)
    print("Защита снята, флеш стёрта.\n"
          "Теперь полностью обесточьте плату на 2-3 с (не кнопкой — отключите питание),\n"
          "затем подайте питание и ДЕРЖИТЕ кнопку: пустой МК не удерживает питание сам.\n"
          "Не отпуская кнопку, запустите: hoverflash.py flash FILE.bin --wait 0")


# ----------------------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wait", type=float, default=60, metavar="SEC",
                    help="сколько секунд ждать включения платы (по умолчанию 60)")
    ap.add_argument("--backup-dir", type=Path, default=DEFAULT_BACKUP_DIR, help="папка резервных копий")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("probe", help="определить МК и состояние защиты")
    b = sub.add_parser("backup", help="сохранить флеш-память")
    b.add_argument("-o", "--output", type=Path)
    u = sub.add_parser("unlock", help="снять защиту (стирает флеш)")
    u.add_argument("-y", "--yes", action="store_true", help="не спрашивать подтверждение")
    f = sub.add_parser("flash", help="записать прошивку")
    f.add_argument("file", type=Path)
    f.add_argument("-y", "--yes", action="store_true", help="не спрашивать подтверждение")
    f.add_argument("--no-backup", action="store_true", help="не делать резервную копию перед записью")
    v = sub.add_parser("verify", help="сравнить флеш с файлом")
    v.add_argument("file", type=Path)
    args = ap.parse_args()

    for attr in ("file",):
        p = getattr(args, attr, None)
        if p is not None:
            p = p.expanduser().resolve()
            if not p.is_file():
                sys.exit(f"Файл не найден: {p}")
            setattr(args, attr, p)

    try:
        chip = probe_wait(args.wait)
    except BoardNotFound:
        sys.exit("Плата не отвечает: проверьте SWCLK/SWDIO/GND и что плата включена.")
    except OpenOCDError as e:
        sys.exit(str(e))
    print(chip.describe())
    print()

    try:
        if args.cmd == "probe":
            pass
        elif args.cmd == "backup":
            do_backup(chip, args.output, args.backup_dir)
        elif args.cmd == "unlock":
            do_unlock(chip, args)
        elif args.cmd == "flash":
            do_flash(chip, args.file, args)
        elif args.cmd == "verify":
            if not do_verify(chip, args.file):
                sys.exit(1)
    except BoardNotFound:
        sys.exit("Связь с платой потеряна (выключилась?).")
    except OpenOCDError as e:
        sys.exit(f"Ошибка openocd: {e}")


if __name__ == "__main__":
    main()
