"""Определение МК, резервная копия, снятие защиты, запись и сверка флеш-памяти."""

import hashlib
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import log, ocd

FLASH_BASE = 0x08000000

STM32F1_DEVIDS = {
    0x412: "low-density", 0x410: "medium-density", 0x414: "high-density",
    0x430: "XL-density", 0x418: "connectivity line",
}


@dataclass
class Chip:
    family: str          # "stm32f1" | "gd32f1" | "at32f403" | "unknown"
    name: str
    core: str
    dbgmcu: int
    flash_kb: int | None
    rdp: bool | None     # True = защита от чтения включена
    uid: str | None
    vendor: str
    stlink: str | None

    @property
    def board_variant(self) -> int:
        """BOARD_VARIANT прошивки FOC для известных нам плат."""
        return 2 if self.family == "at32f403" else 0

    def describe(self) -> str:
        fl = f"{self.flash_kb} КБ" if self.flash_kb else "не определён"
        rdp = {True: "ВКЛЮЧЕНА", False: "выключена", None: "неизвестно"}[self.rdp]
        return (f"ST-Link:     {self.stlink or '?'}\n"
                f"МК:          {self.name}\n"
                f"Ядро:        {self.core}\n"
                f"Производ.:   {self.vendor} (по ROM-таблице отладки)\n"
                f"DBGMCU ID:   0x{self.dbgmcu:08x}\n"
                f"Флеш:        {fl}\n"
                f"Защита чт.:  {rdp}\n"
                f"UID:         {self.uid or '—'}\n"
                f"FOC вариант: BOARD_VARIANT={self.board_variant}")


def probe() -> Chip:
    r = ocd.run(r"""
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

    cpuid = val("CPUID")
    if cpuid is None:
        raise ocd.OpenOCDError("не удалось прочитать регистры ядра", ocd.last_log())
    part = (cpuid >> 4) & 0xFFF
    core = {0xC23: "Cortex-M3", 0xC24: "Cortex-M4", 0xC20: "Cortex-M0"}.get(part, f"part 0x{part:03x}")
    dbg = val("DBGMCU") or 0

    pid1, pid2, pid4 = val("PID1"), val("PID2"), val("PID4")
    vendor = "неизвестно"
    if None not in (pid1, pid2, pid4):
        jep = ((pid1 >> 4) & 0xF) | ((pid2 & 0x7) << 4)
        cont = pid4 & 0xF
        vendor = {(0, 0x20): "STMicroelectronics", (7, 0x51): "GigaDevice", (4, 0x3b): "Artery"}.get(
            (cont, jep), f"JEP106 {cont}:0x{jep:02x}")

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
        flash_kb = 256  # при защите размер не читается; платы гироскутеров — RCT6, 256 КБ
    return Chip(family, name, core, dbg, flash_kb, rdp, uid, vendor, r.get("_STLINK"))


def probe_wait(wait_s: float) -> Chip:
    deadline = time.time() + wait_s
    announced = False
    while True:
        try:
            return probe()
        except ocd.BoardNotFound:
            if time.time() >= deadline:
                raise
            if not announced:
                log.info(f"Жду плату (до {int(wait_s)} с): включите её коротким нажатием кнопки...")
                announced = True
            time.sleep(0.5)


def dump(path: Path, size: int) -> None:
    ocd.run(f"safe_halt\ndump_image {ocd.tcl_path(path)} 0x{FLASH_BASE:08x} 0x{size:x}\nresume\necho @@OK=1\n",
            timeout=600)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def backup(chip: Chip, out: Path | None, backup_dir: Path) -> Path:
    if chip.rdp:
        raise SystemExit("Защита от чтения включена — прочитать прошивку невозможно.")
    if not chip.flash_kb:
        raise SystemExit("Размер флеш-памяти не определён.")
    size = chip.flash_kb * 1024
    prefix = f"{chip.family}_{chip.uid or 'nouid'}_"
    if out is None:
        out = backup_dir / f"{prefix}{time.strftime('%Y%m%d-%H%M%S')}.bin"
    if out.exists():
        raise SystemExit(f"Файл уже существует: {out}")
    with tempfile.TemporaryDirectory() as td:
        a, b = Path(td) / "a.bin", Path(td) / "b.bin"
        log.info(f"Читаю флеш ({chip.flash_kb} КБ), первый проход...")
        dump(a, size)
        log.info("Второй проход...")
        dump(b, size)
        data = a.read_bytes()
        if data != b.read_bytes():
            raise SystemExit("Два чтения не совпали — проблемы со связью, резервная копия не сохранена.")
        # такая же копия этой платы уже есть — не плодим дубликаты
        digest = hashlib.sha256(data).hexdigest()
        for old in sorted(backup_dir.glob(f"{prefix}*.bin")) if backup_dir.exists() else []:
            if sha256(old) == digest:
                log.info(f"Такая резервная копия уже есть: {old}")
                return old
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
    used = len(out.read_bytes().rstrip(b"\xff"))
    log.info(f"Сохранено: {out}\n  sha256 {sha256(out)}\n  последний непустой байт на ~{used // 1024} КБ")
    return out


def verify(fw: Path) -> bool:
    data = fw.read_bytes()
    with tempfile.TemporaryDirectory() as td:
        rb = Path(td) / "rb.bin"
        dump(rb, len(data))
        got = rb.read_bytes()
    if got == data:
        log.info("Сверка: совпадает")
        return True
    first = next(i for i in range(len(data)) if got[i] != data[i])
    log.error(f"Сверка: НЕ СОВПАДАЕТ (первое отличие по адресу 0x{FLASH_BASE + first:08x})")
    return False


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
halt_quiet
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
halt_quiet
flash probe 0
flash write_image erase FWFILE 0x08000000 bin
echo "@@WRITTEN=1"
"""


def confirm(question: str, assume_yes: bool) -> None:
    if assume_yes:
        return
    ans = input(question + " [y/N] ")
    if ans.strip().lower() not in ("y", "yes", "д", "да"):
        raise SystemExit("Отменено.")


def flash(chip: Chip, fw: Path, *, assume_yes: bool, make_backup: bool, backup_dir: Path) -> None:
    data = fw.read_bytes()
    if not data:
        raise SystemExit("Файл прошивки пустой.")
    if chip.flash_kb and len(data) > chip.flash_kb * 1024:
        raise SystemExit("Прошивка больше флеш-памяти МК.")
    if chip.family == "unknown":
        raise SystemExit("МК не опознан — прошивка отменена.")
    if chip.rdp:
        raise SystemExit("Включена защита от чтения. Сначала: hoverflash.py unlock --flash ФАЙЛ "
                         "(сотрёт заводскую прошивку). Если unlock уже был — плату ещё не обесточивали: "
                         "снятие защиты действует только после полного перезапуска питания.")
    if make_backup:
        backup(chip, None, backup_dir)
    confirm(f"Записать {fw.name} ({len(data)} байт) в {chip.name}?", assume_yes)
    tcl = (AT32_FLASH_TCL if chip.family == "at32f403" else STM32_FLASH_TCL).replace("FWFILE", ocd.tcl_path(fw))
    log.info("Стираю и записываю (ядро остановлено, питание удерживается)...")
    r = ocd.run(tcl, timeout=600)
    if r.get("WRITTEN") != "1":
        raise ocd.OpenOCDError("запись не подтверждена", ocd.last_log())
    if not verify(fw):
        raise SystemExit("Прошивка записана с ошибками! Повторите запись.")
    try:
        ocd.run("reset run\necho @@OK=1\n", timeout=30)
    except ocd.OpenOCDError:
        pass
    log.info("Готово. МК перезапущен: на платах гироскутера сброс отпускает самоподхват питания —\n"
             "если плата выключилась, включите её коротким нажатием кнопки.")


def unlock(chip: Chip, *, assume_yes: bool) -> None:
    if chip.family not in ("stm32f1", "gd32f1"):
        raise SystemExit(f"Снятие защиты для {chip.name} не реализовано/не проверено.")
    if chip.rdp is False:
        log.info("Защита уже выключена, ничего не делаю.")
        return
    confirm("Снятие защиты БЕЗВОЗВРАТНО сотрёт всю флеш-память (заводскую прошивку). Продолжить?", assume_yes)
    ocd.run("halt_quiet\nstm32f1x unlock 0\necho @@OK=1\n", timeout=120)
    log.info("Защита снята, флеш стёрта. Новые настройки вступят в силу после перезапуска питания.")


def wait_power_cycle(timeout_s: float = 300) -> Chip:
    """Дождаться, пока плату обесточат и снова включат; вернуть новое состояние МК."""
    log.info("Полностью обесточьте плату на 2-3 с (отключите ЛБП/батарею, не кнопкой),\n"
             "затем подайте питание и ДЕРЖИТЕ кнопку: пустой МК не удерживает питание сам.")
    deadline = time.time() + timeout_s
    while time.time() < deadline:            # ждём пропадания
        try:
            probe()
            time.sleep(0.5)
        except ocd.BoardNotFound:
            log.info("Питание пропало, жду включения...")
            break
    else:
        raise SystemExit("Плата так и не была обесточена.")
    while time.time() < deadline:            # ждём появления
        try:
            chip = probe()
            log.info("Плата снова на связи.")
            return chip
        except ocd.BoardNotFound:
            time.sleep(0.3)
    raise SystemExit("Плата не появилась после перезапуска питания.")
