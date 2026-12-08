"""identify for GD32F1x0 split boards: pin modes of the running (stock) firmware vs the Gen2.x layouts.

GPIO on GD32F1x0 is not the F103 one: ports on AHB at 0x48000000, 2 mode bits per pin (CTL), alternate
function numbers in AFSEL. The layouts are read from the Gen2.x sources (Inc/defines/defines_2-T-L.h),
so a new layout there is picked up without changes here. Only registers are read, the core runs on.
"""

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from . import LOG_DIR, log, ocd
from .chip import Chip
from .i18n import N_, _

PORTS = {"A": 0x48000000, "B": 0x48000400, "C": 0x48000800, "D": 0x48000C00, "F": 0x48001400}
GPIO_REGS = {"CTL": 0x00, "OMODE": 0x04, "PUD": 0x0C, "ISTAT": 0x10, "OCTL": 0x14, "AFSEL0": 0x20, "AFSEL1": 0x24}
RESET_CTL = {"A": 0x28000000}                      # PA13/PA14 = SWD after reset; other ports all inputs
MODES = {0: "in", 1: "out", 2: "AF", 3: "analog"}
TARGET_F130 = 1                                    # Gen2.x TARGET for GD32F130 (layouts 2.1.x)

ROLE_PWM, ROLE_HALL, ROLE_ADC, ROLE_UART = N_("bridge"), N_("hall"), N_("ADC"), N_("UART")
ROLE_LATCH, ROLE_OUT, ROLE_IN = N_("power latch"), N_("output"), N_("input")

# define name -> (role, accepted modes)
RULES = [
    (r"BLDC_[GBY][HL]|TIMER_BLDC_EMERGENCY_SHUTDOWN", ROLE_PWM, {"AF"}),
    (r"HALL_[ABC]", ROLE_HALL, {"in", "AF"}),
    (r"VBATT|CURRENT_DC|PHASE_[ABC]|PHASE_CURRENT_\w", ROLE_ADC, {"analog"}),
    (r"USART\d_(TX|RX)|I2C\d_\w+", ROLE_UART, {"AF"}),
    (r"SELF_HOLD", ROLE_LATCH, {"out"}),
    (r"LED_\w+|UPPER_LED\d?|LOWER_LED|MOSFET_OUT|BUZZER", ROLE_OUT, {"out"}),
    (r"BUTTON(_PU)?|CHARGE_STATE", ROLE_IN, {"in"}),
]
DEFINE_RE = re.compile(r"^\s*#define\s+(\w+)\s+P([A-F])(\d+)\b")


@dataclass
class Layout:
    name: str                                     # "2.1.1"
    pins: dict[str, tuple[str, str, set]]         # define -> (pin "PB2", role, accepted modes)


def load_layouts(gen2_dir: Path, target: int = TARGET_F130) -> list[Layout]:
    out = []
    for f in sorted((gen2_dir / "HoverBoardGigaDevice" / "Inc" / "defines").glob(f"defines_2-{target}-*.h")):
        text = f.read_text(encoding="utf-8", errors="replace")
        local = set(re.findall(r"^\s*#\s*define\s+(\w+)", text, re.M))      # macros this file defines itself
        pins, defined, stack = {}, set(), []      # stack: is each open #if branch active
        for line in text.splitlines():
            d = re.match(r"\s*#\s*(ifdef|ifndef|if|else|elif|endif|define)\b\s*(\w*)", line)
            if d:
                kw, name = d.groups()
                if kw in ("ifdef", "ifndef", "if"):
                    # macros defined in this file decide; others (MASTER_OR_SINGLE, ...) count as true
                    on = name in defined if name in local else True
                    stack.append(True if kw == "if" else (on if kw == "ifdef" else not on))
                    continue
                if kw in ("else", "elif") and stack:
                    stack[-1] = not stack[-1]
                    continue
                if kw == "endif" and stack:
                    stack.pop()
                    continue
            if not all(stack):
                continue
            if d and d.group(1) == "define":
                defined.add(d.group(2))
            m = DEFINE_RE.match(line)
            if not m:
                continue
            name, pin = m.group(1), f"P{m.group(2)}{m.group(3)}"
            for pat, role, modes in RULES:
                if re.fullmatch(pat, name):
                    pins[name] = (pin, role, modes)
                    break
        if pins:
            out.append(Layout(f.stem.removeprefix("defines_").replace("-", "."), pins))
    return out


@dataclass
class Pins:
    regs: dict[str, int]

    def _r(self, port: str, reg: str) -> int:
        return self.regs.get(f"{port}_{reg}", 0)

    def mode(self, pin: str) -> str:
        port, n = pin[1], int(pin[2:])
        return MODES[(self._r(port, "CTL") >> (2 * n)) & 3]

    def af(self, pin: str) -> int:
        port, n = pin[1], int(pin[2:])
        return (self._r(port, "AFSEL0" if n < 8 else "AFSEL1") >> (4 * (n % 8))) & 0xF

    def level(self, pin: str) -> int:
        port, n = pin[1], int(pin[2:])
        return (self._r(port, "OCTL" if self.mode(pin) == "out" else "ISTAT") >> n) & 1

    def describe(self, pin: str) -> str:
        m = self.mode(pin)
        if m == "AF":
            return f"AF{self.af(pin)}"
        if m in ("in", "out"):
            return f"{m}={self.level(pin)}"
        return m

    def blank(self) -> bool:
        return all(self._r(p, "CTL") == RESET_CTL.get(p, 0) for p in PORTS)


def read_pins() -> Pins:
    keys = {f"{p}_{r}": base + off for p, base in PORTS.items() for r, off in GPIO_REGS.items()}
    tcl = "\n".join(f"try32 {k} 0x{a:08x}" for k, a in keys.items())
    raw = ocd.run(tcl)
    return Pins({k: int(raw[k], 16) for k in keys if raw.get(k, "ERR") != "ERR"})


def score(p: Pins, lay: Layout) -> tuple[float, list[tuple[str, str, str, set, bool]]]:
    rows = [(name, pin, role, modes, p.mode(pin) in modes) for name, (pin, role, modes) in lay.pins.items()]
    weight = lambda role: 3 if role in (ROLE_PWM, ROLE_HALL) else 1      # bridge and halls decide
    total = sum(weight(r[2]) for r in rows)
    return (sum(weight(r[2]) for r in rows if r[4]) / total if total else 0.0), rows


def identify(chip: Chip, gen2_dir: Path) -> int:
    layouts = load_layouts(gen2_dir)
    if not layouts:
        log.error(_("No Gen2.x layouts found in {path} (Inc/defines/defines_2-1-*.h).").format(path=gen2_dir))
        return 1
    p = read_pins()
    out = LOG_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}_identify_{chip.uid or 'nouid'}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"chip": chip.name, "uid": chip.uid,
                               "regs": {k: f"0x{v:08x}" for k, v in p.regs.items()}}, indent=2), encoding="utf-8")
    log.debug(f"registers saved: {out}")
    if p.blank():
        log.info(_("All pins are in the reset state — no firmware running (the MCU is erased, or the board is held\n"
                   "on by the button without firmware). The pinout cannot be detected: running firmware is needed."))
        return 1

    results = sorted(((score(p, lay), lay) for lay in layouts), key=lambda x: -x[0][0])
    log.info(_("Match with the Gen2.x layouts for GD32F130 (2.1.x):"))
    for (s, _rows), lay in results[:8]:
        log.info(f"  {lay.name:8} {s * 100:5.1f}%")
    (best_s, rows), best = results[0]
    second = results[1][0][0] if len(results) > 1 else 0.0
    log.info(_("\nLayout {name} in detail:").format(name=best.name))
    for name, pin, role, modes, ok in rows:
        log.info(_("  {mark} {pin:5} {name:30} {role:13} expected {want:6} got {got}").format(
            mark="✔" if ok else "✘", pin=pin, name=name, role=_(role), want="/".join(sorted(modes)), got=p.describe(pin)))

    latch = next((pin for name, (pin, role, _m) in best.pins.items() if role == ROLE_LATCH), None)
    if latch and p.mode(latch) == "out" and not p.level(latch):
        log.info(_("\nThe power latch {pin} is an output but 0: the firmware does not hold the power itself\n"
                   "(the other board of the pair is missing, or the button is held). Check: release the button —\n"
                   "if the board stays on, the latch is another pin.").format(pin=latch))
    tied = [lay for (sc, _r), lay in results if best_s - sc < 0.01]
    if best_s >= 0.9 and len(tied) > 1:
        log.info(_("\nResult: the pins fit {n} layouts equally: {names}. They differ in:").format(
            n=len(tied), names=", ".join(t.name for t in tied)))
        for name in sorted(set().union(*(t.pins for t in tied))):
            pins = [t.pins.get(name, ("—",))[0] for t in tied]
            if len(set(pins)) > 1:
                got = ", ".join(sorted({f"{x} {p.describe(x)}" for x in pins if x != "—"}))
                log.info(f"  {name:30} " + "  ".join(f"{t.name}:{x}" for t, x in zip(tied, pins)) + f"   ({got})")
        log.info(_("The hall order cannot be seen from the pin modes — it is found on the motor."))
        return 0
    if best_s >= 0.9 and best_s - second >= 0.05:
        log.info(_("\nResult: layout {name}. Board file: layout = \"{name}\"; the stock firmware's pins agree.").format(name=best.name))
        return 0
    log.info(_("\nResult: no layout matches confidently. Do not flash Gen2.x before the pins are checked."))
    return 1
