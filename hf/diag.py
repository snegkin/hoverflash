"""Diagnostics of running FOC firmware: reading variables at ELF addresses, monitoring, self-test.

The core is NOT halted — variables are read on the fly through the debug port, the board keeps working.
"""

import json
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import FIRMWARE_DIR, ROOT, log, ocd, tools
from . import elf as elfmod
from .chip import Chip
from .errors import decode_errcode
from .i18n import _

FLASHED_DB = FIRMWARE_DIR / "flashed.json"

# variable: (size in bytes, signed)
SCALARS = {
    "batVoltageCalib": (2, True),     # V*100
    "batVoltage": (2, True),          # raw ADC after the filter
    "board_temp_deg_c": (2, True),    # °C*10
    "main_loop_counter": (4, False),
    "buzzerTimer": (4, False),        # incremented in the 16 kHz interrupt
    "enable": (1, False),
    "timeoutFlgADC": (1, False),
    "timeoutFlgSerial": (1, False),
    "speedAvg": (2, True),
}
# offsets in the controller structures (Inc/BLDC_controller.h)
EXTY = {"errCode": (6, 1, False), "n_mot": (8, 2, True), "iq": (12, 2, True), "id": (14, 2, True)}
EXTU = {"hallA": (4, 1, False), "hallB": (5, 1, False), "hallC": (6, 1, False)}
ADC_FIELDS = ["dcr", "dcl", "rlA", "rlB", "rrB", "rrC", "batt1", "l_tx2", "temp", "l_rx2"]
INPUT = {"raw": (0, 2, True), "cmd": (2, 2, True), "typ": (4, 1, False), "min": (6, 2, True), "max": (10, 2, True)}

GPIO = {"A": 0x40010800, "B": 0x40010C00, "C": 0x40011000}
IDR, ODR = 0x08, 0x0C
# BOARD_VARIANT -> power latch (output) and button (input) pins: (port, bit)
PINS = {
    0: {"latch": ("A", 5), "button": ("A", 1)},
    1: {"latch": ("C", 15), "button": ("B", 9)},
    2: {"latch": ("C", 9), "button": ("A", 1)},
    3: {"latch": ("C", 13), "button": ("C", 14)},
}


def board_pins(chip: Chip, meta: dict) -> dict:
    """Latch and button pins: from the board file of the built firmware, else by BOARD_VARIANT."""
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


# ----------------------------------------------------------------------------- ELF and flashed firmware records

def symbols(elf: Path) -> dict[str, int]:
    return elfmod.symbols(elf)


def record_flash(chip: Chip, fw: Path) -> None:
    db = json.loads(FLASHED_DB.read_text(encoding="utf-8")) if FLASHED_DB.exists() else {}
    elf = fw.with_suffix(".elf")
    def rel(p: Path) -> str:          # inside the hoverflash folder: relative, so the folder can be moved
        p = p.resolve()
        return p.relative_to(ROOT).as_posix() if ROOT in p.parents else str(p)

    db[chip.uid or "unknown"] = {"bin": rel(fw), "elf": rel(elf) if elf.exists() else None,
                                 "family": chip.family, "date": time.strftime("%Y-%m-%d %H:%M:%S")}
    FLASHED_DB.parent.mkdir(parents=True, exist_ok=True)
    FLASHED_DB.write_text(json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8")


def probe_hints(chip: Chip) -> None:
    """After probe: what this board was last flashed with, and the next step from here."""
    db = json.loads(FLASHED_DB.read_text(encoding="utf-8")) if FLASHED_DB.exists() else {}
    rec = db.get(chip.uid or "unknown")
    if rec:
        log.info(_("Last flashed by hoverflash: {file} ({date}).").format(file=Path(rec["bin"]).name, date=rec["date"]))
    first = "gen2-idle" if chip.family == "gd32f130" else "bench"
    if chip.rdp:
        log.info(_("Next: identify (the layout, while the stock firmware runs) → unlock (ERASES the stock firmware)\n"
                   "→ flash the first firmware: build {first} --board NAME, then flash it holding the power button\n"
                   "(an erased board has no self-hold). Details: README, \"From a stock board to a ride\".").format(first=first))
    elif not rec:
        log.info(_("Next: identify (the layout), backup (a copy of the current firmware), then the first firmware:\n"
                   "build {first} --board NAME and flash. Details: README, \"From a stock board to a ride\".").format(first=first))


def find_elf(chip: Chip, elf: Path | None) -> tuple[Path, dict]:
    if elf is None:
        db = json.loads(FLASHED_DB.read_text(encoding="utf-8")) if FLASHED_DB.exists() else {}
        rec = db.get(chip.uid or "unknown")
        if not rec or not rec.get("elf"):
            raise SystemExit(_("I do not know which firmware this board runs. Flash it with hoverflash flash "
                               "(a file from firmware/), check it with verify, or pass --elf PATH.elf"))
        elf = Path(rec["elf"])
        if not elf.is_absolute():
            elf = ROOT / elf
    if not elf.exists():
        raise SystemExit(_("ELF not found: {path}").format(path=elf))
    meta_path = elf.with_suffix(".json")
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    return elf, meta


def elf_matches_flash(elf: Path) -> bool:
    """Compare the vector table (first 256 bytes) of the firmware and the flash."""
    with tempfile.TemporaryDirectory() as td:
        rb = Path(td) / "rb.bin"
        ocd.run(f"dump_image {ocd.tcl_path(rb)} 0x08000000 256\necho @@OK=1\n")
        return elfmod.Elf(elf).image()[:256] == rb.read_bytes()[:256]


# ----------------------------------------------------------------------------- snapshot

def _tcl_snapshot(syms: dict[str, int], pins: dict) -> str:
    lines = []

    def rd(key, addr, size):
        w = {1: 8, 2: 16, 4: 32}[size]
        lines.append(f'tryN {key} 0x{addr:08x} {w} 1')

    for name, (size, _signed_) in SCALARS.items():
        if name in syms:
            rd(name, syms[name], size)
    for side in ("Left", "Right"):
        base = syms.get(f"rtY_{side}")
        if base is not None:
            for f, (off, size, _signed_) in EXTY.items():
                rd(f"Y{side}_{f}", base + off, size)
        base = syms.get(f"rtU_{side}")
        if base is not None:
            for f, (off, size, _signed_) in EXTU.items():
                rd(f"U{side}_{f}", base + off, size)
    if "adc_buffer" in syms:
        lines.append(f'tryN ADC 0x{syms["adc_buffer"]:08x} 16 {len(ADC_FIELDS)}')
    for inp in ("input1", "input2"):
        if inp in syms:
            for f, (off, size, _signed_) in INPUT.items():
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
    s = [_("Bat {v:5.2f}V").format(v=bat / 100) if bat is not None else _("Bat ?"),
         f"T {tmp / 10:4.1f}°C" if tmp is not None else "T ?",
         _("latch {v}").format(v=v.get("latch", "?")), _("button {v}").format(v=v.get("button", "?")),
         _("Hall L {l} R {r}").format(l=fmt_hall(v, "Left"), r=fmt_hall(v, "Right")),
         _("rpm L {l} R {r}").format(l=v.get("YLeft_n_mot", "?"), r=v.get("YRight_n_mot", "?")),
         f"err L {v.get('YLeft_errCode', '?')} R {v.get('YRight_errCode', '?')}",
         _("handles {a}/{b}").format(a=v.get("input1_raw", "?"), b=v.get("input2_raw", "?")),
         _("ADC timeout {v}").format(v=v.get("timeoutFlgADC", "?")), _("enable {v}").format(v=v.get("enable", "?"))]
    return " | ".join(s)


# ----------------------------------------------------------------------------- commands

def monitor(chip: Chip, elf: Path | None, duration: float, interval: float) -> None:
    elf, meta = find_elf(chip, elf)
    syms = symbols(elf)
    variant = board_pins(chip, meta)
    log.info(_("Firmware: {file} ({title}), board {board}").format(
        file=elf.name, title=_(meta["title"]) if meta.get("title") else _("no description"), board=meta.get("board", "?")))
    if not elf_matches_flash(elf):
        log.warn(_("the flash content does not match this ELF — values may be wrong"))
    log.info(_("Ctrl+C to quit\n"))
    end = time.time() + duration
    try:
        while time.time() < end:
            snap = snapshot(syms, variant)
            log.info(time.strftime("%H:%M:%S ") + format_line(snap.v))
            time.sleep(max(0.0, interval))
    except ocd.BoardNotFound:
        log.warn(_("the board stopped answering (turned off?)"))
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
    res.append(Check(_("Firmware in flash = ELF"), "PASS" if match else "FAIL",
                     elf.name if match else _("the flash holds other firmware — reflash or pass the right --elf")))
    variant = board_pins(chip, meta)
    a = snapshot(syms, variant)
    time.sleep(1.0)
    b = snapshot(syms, variant)
    dt = b.t - a.t
    va, vb = a.v, b.v

    loops = (vb.get("main_loop_counter", 0) - va.get("main_loop_counter", 0)) / dt
    res.append(Check(_("Main loop"), "PASS" if 100 <= loops <= 400 else "FAIL",
                     _("{n:.0f} iterations/s (normal ~200)").format(n=loops)
                     + ("" if loops > 0 else _(" — the loop is stuck (core halted/hung?)"))))
    isr = (vb.get("buzzerTimer", 0) - va.get("buzzerTimer", 0)) / dt
    res.append(Check(_("Control interrupt (16 kHz)"), "PASS" if 14000 <= isr <= 18000 else "FAIL",
                     _("{n:.0f} Hz").format(n=isr) + ("" if isr > 1000 else _(" — PWM/ADC/DMA not running (clocks?)"))))

    latch = vb.get("latch")
    res.append(Check(_("Power latch"), "PASS" if latch == 1 else "FAIL",
                     _("held") if latch == 1 else _("the latch pin is 0 — wrong board file for this board?")))
    btn = vb.get("button")
    res.append(Check(_("Power button"), "PASS" if btn == 0 else "WARN",
                     _("released") if btn == 0 else _("reads as pressed (do not hold the button during the test)")))

    bat = vb.get("batVoltageCalib")
    if bat is not None:
        volts = bat / 100
        lo, hi = cells * 3.3, cells * 4.25
        st = "PASS" if lo <= volts <= hi else ("WARN" if volts < lo else "FAIL")
        res.append(Check(_("Battery voltage"), st,
                         _("{v:.2f} V at {cells}S (normal {lo:.0f}–{hi:.0f} V). If it differs from the real one, "
                           "calibrate: hoverflash.py calibrate-battery --volts V (raw ADC: {raw})").format(
                             v=volts, cells=cells, lo=lo, hi=hi, raw=vb.get("batVoltage"))))
    tmp = vb.get("board_temp_deg_c")
    if tmp is not None:
        c = tmp / 10
        res.append(Check(_("Board temperature"), "PASS" if 0 <= c <= 60 else "WARN", f"{c:.1f} °C"))

    adc = vb.get("adc", {})
    bad = [k for k in ("dcr", "dcl", "rlA", "rlB", "rrB", "rrC") if k in adc and not (100 < adc[k] < 3995)]
    res.append(Check(_("Current sensors (ADC)"), "PASS" if adc and not bad else "FAIL",
                     (_("saturated: ") + ", ".join(f"{k}={adc[k]}" for k in bad)) if bad else
                     ", ".join(f"{k}={adc.get(k)}" for k in ("dcl", "dcr", "rlA", "rlB", "rrB", "rrC"))))

    for side, motor in (("Left", _("Left motor")), ("Right", _("Right motor"))):
        code = vb.get(f"Y{side}_errCode")
        hall = fmt_hall(vb, side)
        if code is None:
            continue
        st = "PASS" if code == 0 else "WARN"
        hint = "" if code == 0 else _(" (expected if the motors are not connected)")
        res.append(Check(_("{motor}: errors").format(motor=motor), st, "; ".join(decode_errcode(code)) + hint))
        hst = "WARN" if hall in ("000", "111") else "PASS"
        res.append(Check(_("{motor}: hall sensors").format(motor=motor), hst,
                         hall + (_(" — all lines equal: sensors not connected/no 5 V supply") if hst == "WARN" else "")))

    if "timeoutFlgADC" in vb:
        t = vb["timeoutFlgADC"]
        res.append(Check(_("Handles (ADC)"), "PASS" if t == 0 else "WARN",
                         _("input1={a} input2={b}").format(a=vb.get("input1_raw"), b=vb.get("input2_raw")) +
                         ("" if t == 0 else _(" — timeout: handles not connected, out of range or calibration needed "
                                              "(button >5 s, press the handles fully, short press)"))))
        # Handles must be released during the test. If an input is far from its minimum, the handle is
        # pressed or the input is floating (handle not connected): the ADC may then read any value inside
        # the valid range and the firmware takes it for throttle/brake.
        for inp, what in (("input1", _("input 1 (brake)")), ("input2", _("input 2 (throttle)"))):
            raw, lo, hi, typ = (vb.get(f"{inp}_{k}") for k in ("raw", "min", "max", "typ"))
            if None in (raw, lo, hi) or typ == 0 or hi <= lo:
                continue
            pct = (raw - lo) / (hi - lo) * 100
            if pct > 10 and t == 0:
                res.append(Check(_("Handle at rest, {what}").format(what=what), "WARN",
                                 _("{raw} = {pct:.0f}% of travel (range {lo}..{hi}). The handle is pressed or the "
                                   "input is floating — do NOT connect motors without handles: the firmware may "
                                   "take it for throttle").format(raw=raw, pct=pct, lo=lo, hi=hi)))
            else:
                res.append(Check(_("Handle at rest, {what}").format(what=what), "PASS",
                                 _("{raw} ({pct:.0f}% of travel)").format(raw=raw, pct=max(pct, 0))))
    return res


def print_tests(results: list[Check]) -> int:
    marks = {"PASS": "✔", "WARN": "!", "FAIL": "✘", "INFO": "·"}
    for c in results:
        log.info(f" {marks[c.status]} {c.status:4} {c.name}: {c.detail}")
    fails = sum(c.status == "FAIL" for c in results)
    warns = sum(c.status == "WARN" for c in results)
    log.info(_("\nTotal: {ok} OK, {warns} warnings, {fails} errors").format(
        ok=len(results) - fails - warns, warns=warns, fails=fails))
    return 1 if fails else 0


# ----------------------------------------------------------------------------- environment

def doctor() -> int:
    ok = True

    def item(good: bool, name: str, detail: str, critical: bool = True):
        nonlocal ok
        log.info(f" {'✔' if good else ('✘' if critical else '!')} {name}: {detail}")
        if not good and critical:
            ok = False

    for tool in ("openocd", "arm-none-eabi-gcc", "make", "git"):
        p = tools.which(tool)
        item(bool(p), tool, p or tools.hint(tool), critical=tool == "openocd")
    log.info(_("   (the compiler and make are needed only for build; git — only to record the firmware commit)"))
    st = None
    if sys.platform == "linux":
        try:
            lsusb = subprocess.run(["lsusb"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
            st = [l for l in lsusb.splitlines() if "0483:" in l]
            item(bool(st), _("ST-Link on USB"), st[0].split("ID ")[-1] if st else _("not found"))
        except FileNotFoundError:
            st = None
    elif sys.platform == "win32":
        log.info(_("   Windows: the ST-Link needs the ST driver (STSW-LINK009) or WinUSB set with Zadig, "
                   "otherwise openocd does not see it"))
    if st is None or st:
        try:
            r = ocd.run("echo @@OK=1\n")
            ver = r.get("_STLINK")
        except ocd.BoardNotFound as e:
            m = re.search(r"STLINK (V\d+J\d+\w*)", e.log_text)
            ver = m.group(1) if m else None
            log.info(_("   (the board does not answer — fine if it is off)"))
        except ocd.OpenOCDError as e:
            ver = None
            ocd.report(e)
        if ver:
            j = int(re.search(r"J(\d+)", ver).group(1))
            item(j >= 30, _("ST-Link firmware"), ver + ("" if j >= 30 else
                 _(" — old: clones with this version could not access memory; update it (STSW-LINK007)")),
                 critical=False)
    from .build import DEFAULT_FOC_DIR
    item((DEFAULT_FOC_DIR / "Makefile").exists(), _("FOC sources"), str(DEFAULT_FOC_DIR), critical=False)
    return 0 if ok else 1
