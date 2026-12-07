"""Диагностика работающей прошивки FOC: чтение переменных по адресам из ELF, мониторинг, автотест.

Ядро НЕ останавливается — переменные читаются на лету через отладочный порт, плата работает как обычно.
"""

import json
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import FIRMWARE_DIR, log, ocd
from .chip import Chip
from .errors import decode_errcode

FLASHED_DB = FIRMWARE_DIR / "flashed.json"

# переменная: (размер в байтах, знаковая)
SCALARS = {
    "batVoltageCalib": (2, True),     # В*100
    "batVoltage": (2, True),          # сырое АЦП после фильтра
    "board_temp_deg_c": (2, True),    # °C*10
    "main_loop_counter": (4, False),
    "buzzerTimer": (4, False),        # инкремент в прерывании 16 кГц
    "enable": (1, False),
    "timeoutFlgADC": (1, False),
    "timeoutFlgSerial": (1, False),
    "speedAvg": (2, True),
}
# смещения в структурах контроллера (Inc/BLDC_controller.h)
EXTY = {"errCode": (6, 1, False), "n_mot": (8, 2, True), "iq": (12, 2, True), "id": (14, 2, True)}
EXTU = {"hallA": (4, 1, False), "hallB": (5, 1, False), "hallC": (6, 1, False)}
ADC_FIELDS = ["dcr", "dcl", "rlA", "rlB", "rrB", "rrC", "batt1", "l_tx2", "temp", "l_rx2"]
INPUT = {"raw": (0, 2, True), "cmd": (2, 2, True), "typ": (4, 1, False), "min": (6, 2, True), "max": (10, 2, True)}

GPIO = {"A": 0x40010800, "B": 0x40010C00, "C": 0x40011000}
IDR, ODR = 0x08, 0x0C
# BOARD_VARIANT -> выводы самоподхвата (выход) и кнопки (вход): (порт, бит)
PINS = {
    0: {"latch": ("A", 5), "button": ("A", 1)},
    1: {"latch": ("C", 15), "button": ("B", 9)},
    2: {"latch": ("C", 9), "button": ("A", 1)},
    3: {"latch": ("C", 13), "button": ("C", 14)},
}


def board_pins(chip: Chip, meta: dict) -> dict:
    """Выводы самоподхвата и кнопки: из файла платы собранной прошивки, иначе — по BOARD_VARIANT."""
    from . import boards as boardsmod
    name = meta.get("board")
    if name:
        try:
            b = boardsmod.load(name)
            return {"latch": b.latch(), "button": b.button()}
        except boardsmod.BoardError:
            pass
    v = meta.get("board_variant")
    return PINS.get(int(v) if v is not None else chip.board_variant, PINS[0])


# ----------------------------------------------------------------------------- ELF и учёт прошитого

def symbols(elf: Path) -> dict[str, int]:
    nm = shutil.which("arm-none-eabi-nm")
    if not nm:
        raise SystemExit("нет arm-none-eabi-nm (sudo apt install binutils-arm-none-eabi)")
    out = subprocess.run([nm, str(elf)], capture_output=True, text=True, check=True).stdout
    syms = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[1] in "bBdD":
            syms[parts[2]] = int(parts[0], 16)
    return syms


def record_flash(chip: Chip, fw: Path) -> None:
    db = json.loads(FLASHED_DB.read_text()) if FLASHED_DB.exists() else {}
    elf = fw.with_suffix(".elf")
    db[chip.uid or "unknown"] = {"bin": str(fw), "elf": str(elf) if elf.exists() else None,
                                 "family": chip.family, "date": time.strftime("%Y-%m-%d %H:%M:%S")}
    FLASHED_DB.parent.mkdir(parents=True, exist_ok=True)
    FLASHED_DB.write_text(json.dumps(db, ensure_ascii=False, indent=2))


def find_elf(chip: Chip, elf: Path | None) -> tuple[Path, dict]:
    if elf is None:
        db = json.loads(FLASHED_DB.read_text()) if FLASHED_DB.exists() else {}
        rec = db.get(chip.uid or "unknown")
        if not rec or not rec.get("elf"):
            raise SystemExit("Не знаю, какая прошивка записана в эту плату. Прошейте её через hoverflash flash "
                             "(файл из firmware/) или укажите --elf ПУТЬ.elf")
        elf = Path(rec["elf"])
    if not elf.exists():
        raise SystemExit(f"ELF не найден: {elf}")
    meta_path = elf.with_suffix(".json")
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    return elf, meta


def elf_matches_flash(elf: Path) -> bool:
    """Сравнить таблицу векторов (первые 256 байт) прошивки и флеш-памяти."""
    objcopy = shutil.which("arm-none-eabi-objcopy")
    with tempfile.TemporaryDirectory() as td:
        binp, rb = Path(td) / "e.bin", Path(td) / "rb.bin"
        subprocess.run([objcopy, "-O", "binary", str(elf), str(binp)], check=True)
        ocd.run(f"dump_image {ocd.tcl_path(rb)} 0x08000000 256\necho @@OK=1\n")
        return binp.read_bytes()[:256] == rb.read_bytes()[:256]


# ----------------------------------------------------------------------------- чтение снимка

def _tcl_snapshot(syms: dict[str, int], pins: dict) -> str:
    lines = []

    def rd(key, addr, size):
        w = {1: 8, 2: 16, 4: 32}[size]
        lines.append(f'tryN {key} 0x{addr:08x} {w} 1')

    for name, (size, _) in SCALARS.items():
        if name in syms:
            rd(name, syms[name], size)
    for side in ("Left", "Right"):
        base = syms.get(f"rtY_{side}")
        if base is not None:
            for f, (off, size, _) in EXTY.items():
                rd(f"Y{side}_{f}", base + off, size)
        base = syms.get(f"rtU_{side}")
        if base is not None:
            for f, (off, size, _) in EXTU.items():
                rd(f"U{side}_{f}", base + off, size)
    if "adc_buffer" in syms:
        lines.append(f'tryN ADC 0x{syms["adc_buffer"]:08x} 16 {len(ADC_FIELDS)}')
    for inp in ("input1", "input2"):
        if inp in syms:
            for f, (off, size, _) in INPUT.items():
                rd(f"{inp}_{f}", syms[inp] + off, size)
    lines.append(f"tryN LATCH_ODR 0x{GPIO[pins['latch'][0]] + ODR:08x} 32 1")
    lines.append(f"tryN BUTTON_IDR 0x{GPIO[pins['button'][0]] + IDR:08x} 32 1")
    return "\n".join(lines)


def _signed(v: int, size: int) -> int:
    bits = size * 8
    return v - (1 << bits) if v >= 1 << (bits - 1) else v


@dataclass
class Snapshot:
    t: float
    v: dict

    def get(self, k, default=None):
        return self.v.get(k, default)


def _parse(raw: dict, pins: dict) -> dict:
    v = {}
    for k, s in raw.items():
        if k.startswith("_") or s == "ERR":
            continue
        nums = [int(x, 0) for x in s.split()]
        v[k] = nums if len(nums) > 1 else nums[0]
    for name, (size, signed) in SCALARS.items():
        if name in v and signed:
            v[name] = _signed(v[name], size)
    for side in ("Left", "Right"):
        for f, (off, size, signed) in EXTY.items():
            k = f"Y{side}_{f}"
            if k in v and signed:
                v[k] = _signed(v[k], size)
    for inp in ("input1", "input2"):
        for f, (off, size, signed) in INPUT.items():
            k = f"{inp}_{f}"
            if k in v and signed:
                v[k] = _signed(v[k], size)
    if isinstance(v.get("ADC"), list):
        v["adc"] = dict(zip(ADC_FIELDS, v.pop("ADC")))
    if "LATCH_ODR" in v:
        v["latch"] = (v["LATCH_ODR"] >> pins["latch"][1]) & 1
    if "BUTTON_IDR" in v:
        v["button"] = (v["BUTTON_IDR"] >> pins["button"][1]) & 1
    return v


def snapshot(syms, pins) -> Snapshot:
    raw = ocd.run(_tcl_snapshot(syms, pins))
    return Snapshot(time.time(), _parse(raw, pins))


def fmt_hall(v, side):
    h = [v.get(f"U{side}_hall{c}") for c in "ABC"]
    return "?" if None in h else "".join(str(x) for x in h)


def format_line(v: dict) -> str:
    bat = v.get("batVoltageCalib")
    tmp = v.get("board_temp_deg_c")
    s = [f"Бат {bat / 100:5.2f}В" if bat is not None else "Бат ?",
         f"T {tmp / 10:4.1f}°C" if tmp is not None else "T ?",
         f"самоподхв {v.get('latch', '?')}", f"кнопка {v.get('button', '?')}",
         f"Холл L {fmt_hall(v, 'Left')} R {fmt_hall(v, 'Right')}",
         f"об/мин L {v.get('YLeft_n_mot', '?')} R {v.get('YRight_n_mot', '?')}",
         f"err L {v.get('YLeft_errCode', '?')} R {v.get('YRight_errCode', '?')}",
         f"ручки {v.get('input1_raw', '?')}/{v.get('input2_raw', '?')}",
         f"АЦП-таймаут {v.get('timeoutFlgADC', '?')}", f"вкл {v.get('enable', '?')}"]
    return " | ".join(s)


# ----------------------------------------------------------------------------- команды

def monitor(chip: Chip, elf: Path | None, duration: float, interval: float) -> None:
    elf, meta = find_elf(chip, elf)
    syms = symbols(elf)
    variant = board_pins(chip, meta)
    log.info(f"Прошивка: {elf.name} ({meta.get('title', 'без описания')}), плата {meta.get('board', '?')}")
    if not elf_matches_flash(elf):
        log.warn("содержимое флеш-памяти не совпадает с этим ELF — значения могут быть неверными")
    log.info("Ctrl+C — выход\n")
    end = time.time() + duration
    try:
        while time.time() < end:
            snap = snapshot(syms, variant)
            log.info(time.strftime("%H:%M:%S ") + format_line(snap.v))
            time.sleep(max(0.0, interval))
    except ocd.BoardNotFound:
        log.warn("плата перестала отвечать (выключилась?)")
    except KeyboardInterrupt:
        pass


@dataclass
class Check:
    name: str
    status: str   # PASS / WARN / FAIL / INFO
    detail: str


def run_tests(chip: Chip, elf: Path | None) -> list[Check]:
    elf, meta = find_elf(chip, elf)
    syms = symbols(elf)
    cells = int(meta.get("set", {}).get("BAT_CELLS", 10))
    res: list[Check] = []

    match = elf_matches_flash(elf)
    res.append(Check("Прошивка во флеш = ELF", "PASS" if match else "FAIL",
                     elf.name if match else "во флеш другая прошивка — перепрошейте или укажите верный --elf"))
    variant = board_pins(chip, meta)
    a = snapshot(syms, variant)
    time.sleep(1.0)
    b = snapshot(syms, variant)
    dt = b.t - a.t
    va, vb = a.v, b.v

    loops = (vb.get("main_loop_counter", 0) - va.get("main_loop_counter", 0)) / dt
    res.append(Check("Основной цикл", "PASS" if 100 <= loops <= 400 else "FAIL",
                     f"{loops:.0f} итераций/с (норма ~200)" + ("" if loops > 0 else " — цикл стоит (ядро остановлено/зависло?)")))
    isr = (vb.get("buzzerTimer", 0) - va.get("buzzerTimer", 0)) / dt
    res.append(Check("Прерывание управления (16 кГц)", "PASS" if 14000 <= isr <= 18000 else "FAIL",
                     f"{isr:.0f} Гц" + ("" if isr > 1000 else " — ШИМ/АЦП/DMA не работают (тактирование?)")))

    latch = vb.get("latch")
    res.append(Check("Самоподхват питания", "PASS" if latch == 1 else "FAIL",
                     "удерживается" if latch == 1 else "вывод самоподхвата в 0 — неверный BOARD_VARIANT для этой платы?"))
    btn = vb.get("button")
    res.append(Check("Кнопка питания", "PASS" if btn == 0 else "WARN",
                     "отпущена" if btn == 0 else "читается нажатой (не держите кнопку во время теста)"))

    bat = vb.get("batVoltageCalib")
    if bat is not None:
        volts = bat / 100
        lo, hi = cells * 3.3, cells * 4.25
        st = "PASS" if lo <= volts <= hi else ("WARN" if volts < lo else "FAIL")
        res.append(Check("Напряжение батареи", st,
                         f"{volts:.2f} В при {cells}S (норма {lo:.0f}–{hi:.0f} В). "
                         f"Если отличается от реального — откалибруйте BAT_CALIB_ADC/BAT_CALIB_REAL_VOLTAGE "
                         f"(сырое АЦП: {vb.get('batVoltage')})"))
    tmp = vb.get("board_temp_deg_c")
    if tmp is not None:
        c = tmp / 10
        res.append(Check("Температура платы", "PASS" if 0 <= c <= 60 else "WARN", f"{c:.1f} °C"))

    adc = vb.get("adc", {})
    bad = [k for k in ("dcr", "dcl", "rlA", "rlB", "rrB", "rrC") if k in adc and not (100 < adc[k] < 3995)]
    res.append(Check("Датчики тока (АЦП)", "PASS" if adc and not bad else "FAIL",
                     ("в насыщении: " + ", ".join(f"{k}={adc[k]}" for k in bad)) if bad else
                     ", ".join(f"{k}={adc.get(k)}" for k in ("dcl", "dcr", "rlA", "rlB", "rrB", "rrC"))))

    for side, ru in (("Left", "левый"), ("Right", "правый")):
        code = vb.get(f"Y{side}_errCode")
        hall = fmt_hall(vb, side)
        if code is None:
            continue
        st = "PASS" if code == 0 else "WARN"
        hint = "" if code == 0 else " (если моторы не подключены — это ожидаемо)"
        res.append(Check(f"Мотор {ru}: ошибки", st, "; ".join(decode_errcode(code)) + hint))
        hst = "WARN" if hall in ("000", "111") else "PASS"
        res.append(Check(f"Мотор {ru}: датчики Холла", hst,
                         f"{hall}" + (" — все линии одинаковы: датчики не подключены/нет питания 5 В" if hst == "WARN" else "")))

    if "timeoutFlgADC" in vb:
        t = vb["timeoutFlgADC"]
        res.append(Check("Ручки (АЦП)", "PASS" if t == 0 else "WARN",
                         f"вход1={vb.get('input1_raw')} вход2={vb.get('input2_raw')}" +
                         ("" if t == 0 else " — таймаут: ручки не подключены, вне диапазона или нужна калибровка "
                                             "(кнопка >5 с, прожать ручки, коротко нажать)")))
        # Ручки должны быть отпущены во время теста. Если вход далеко от минимума — ручка нажата
        # или вход висит в воздухе (ручка не подключена): тогда АЦП может показать любое значение
        # в допустимом диапазоне, и прошивка примет его за газ/тормоз.
        for inp, ru in (("input1", "вход 1 (тормоз)"), ("input2", "вход 2 (газ)")):
            raw, lo, hi, typ = (vb.get(f"{inp}_{k}") for k in ("raw", "min", "max", "typ"))
            if None in (raw, lo, hi) or typ == 0 or hi <= lo:
                continue
            pct = (raw - lo) / (hi - lo) * 100
            if pct > 10 and t == 0:
                res.append(Check(f"Покой ручки, {ru}", "WARN",
                                 f"{raw} = {pct:.0f}% хода (диапазон {lo}..{hi}). Ручка нажата или вход висит "
                                 f"в воздухе — НЕ подключайте моторы без ручек: прошивка может принять это за газ"))
            else:
                res.append(Check(f"Покой ручки, {ru}", "PASS", f"{raw} ({max(pct, 0):.0f}% хода)"))
    return res


def print_tests(results: list[Check]) -> int:
    marks = {"PASS": "✔", "WARN": "!", "FAIL": "✘", "INFO": "·"}
    for c in results:
        log.info(f" {marks[c.status]} {c.status:4} {c.name}: {c.detail}")
    fails = sum(c.status == "FAIL" for c in results)
    warns = sum(c.status == "WARN" for c in results)
    log.info(f"\nИтого: {len(results) - fails - warns} OK, {warns} предупреждений, {fails} ошибок")
    return 1 if fails else 0


# ----------------------------------------------------------------------------- окружение

def doctor() -> int:
    ok = True

    def item(good: bool, name: str, detail: str, critical: bool = True):
        nonlocal ok
        log.info(f" {'✔' if good else ('✘' if critical else '!')} {name}: {detail}")
        if not good and critical:
            ok = False

    for tool, pkg in (("openocd", "openocd"), ("arm-none-eabi-gcc", "gcc-arm-none-eabi"),
                      ("arm-none-eabi-nm", "binutils-arm-none-eabi"), ("make", "make"), ("git", "git")):
        p = shutil.which(tool)
        item(bool(p), tool, p or f"не найден (sudo apt install {pkg})", critical=tool in ("openocd",))
    try:
        lsusb = subprocess.run(["lsusb"], capture_output=True, text=True).stdout
    except FileNotFoundError:
        lsusb = ""
    st = [l for l in lsusb.splitlines() if "0483:" in l]
    item(bool(st), "ST-Link на USB", st[0].split("ID ")[-1] if st else "не найден")
    if st:
        try:
            r = ocd.run("echo @@OK=1\n")
            ver = r.get("_STLINK")
        except ocd.BoardNotFound as e:
            m = re.search(r"STLINK (V\d+J\d+\w*)", e.log_text)
            ver = m.group(1) if m else None
            log.info("   (плата не отвечает — это нормально, если она выключена)")
        except ocd.OpenOCDError as e:
            ver = None
            ocd.report(e)
        if ver:
            j = int(re.search(r"J(\d+)", ver).group(1))
            item(j >= 30, "Прошивка ST-Link", ver + ("" if j >= 30 else
                 " — старая: у клонов с такой версией не работал доступ к памяти; обновите (STSW-LINK007)"),
                 critical=False)
    from .build import DEFAULT_FOC_DIR
    item((DEFAULT_FOC_DIR / "Makefile").exists(), "Исходники FOC", str(DEFAULT_FOC_DIR), critical=False)
    return 0 if ok else 1
