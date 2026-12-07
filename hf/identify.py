"""Board pinout detection from the pin setup of the running firmware.

Peripheral registers are only read, the core is not halted. Works with read protection on:
it locks the flash, not the GPIO/timer/ADC registers.
Compares pin modes (output / input / analog / alternate function) with the pinouts
of the known board files (boards/*.toml).
"""

import json
import time
from dataclasses import dataclass, field

from . import LOG_DIR, log, ocd
from .chip import Chip
from .i18n import N_, _

PORTS = {"A": 0x40010800, "B": 0x40010C00, "C": 0x40011000, "D": 0x40011400}
RESET_CR = 0x44444444

REGS = {
    "APB2EN": 0x40021018, "AFIO_MAPR": 0x40010004,
    "TIM1_CR1": 0x40012C00, "TIM1_CCER": 0x40012C20, "TIM1_BDTR": 0x40012C44,
    "TIM8_CR1": 0x40013400, "TIM8_CCER": 0x40013420, "TIM8_BDTR": 0x40013444,
}
for _p, _b in PORTS.items():
    REGS.update({f"GPIO{_p}_CRL": _b, f"GPIO{_p}_CRH": _b + 4, f"GPIO{_p}_IDR": _b + 8, f"GPIO{_p}_ODR": _b + 12})
for _n, _b in (("ADC1", 0x40012400), ("ADC2", 0x40012800), ("ADC3", 0x40013C00)):
    REGS.update({f"{_n}_CR2": _b + 0x08, f"{_n}_SQR1": _b + 0x2C, f"{_n}_SQR2": _b + 0x30,
                 f"{_n}_SQR3": _b + 0x34, f"{_n}_JSQR": _b + 0x38})

# ADC channel -> pin (STM32F103/GD32F103/AT32F403, 64-pin package)
ADC_PIN = {**{c: f"PA{c}" for c in range(8)}, 8: "PB0", 9: "PB1", **{10 + i: f"PC{i}" for i in range(6)}}

PWM = ["PA8", "PA9", "PA10", "PB13", "PB14", "PB15", "PC6", "PC7", "PC8", "PA7", "PB0", "PB1"]
PHASE_CUR = ["PA0", "PC3", "PC4", "PC5"]
HALLS_STD = ["PB5", "PB6", "PB7", "PC10", "PC11", "PC12"]
ROLE_PWM, ROLE_PHASE, ROLE_LATCH = N_("PWM"), N_("phase current"), N_("power latch")


@dataclass
class Variant:
    num: int
    title: str
    boards: list[str]
    pins: dict[str, tuple[str, str]]          # pin -> (expected mode, role)
    mcu: str | None = None                    # if the pinout is tied to an MCU family


def _from_board(b) -> Variant:
    pins = {p: ("af", ROLE_PWM) for p in PWM}
    pins.update({p: ("analog", ROLE_PHASE) for p in PHASE_CUR})
    pins.update({b.pins["dc_left"]: ("analog", N_("DC current")), b.pins["dc_right"]: ("analog", N_("DC current"))})
    pins.update({p: ("in", N_("hall sensor")) for p in [*b.hall_left, *b.hall_right]})
    pins[b.pins["latch"]] = ("latch", ROLE_LATCH)
    pins[b.pins["buzzer"]] = ("out", N_("buzzer"))
    pins[b.pins["button"]] = ("in", N_("button"))
    pins[b.pins["vbat"]] = ("analog", N_("battery"))
    pins.setdefault(b.pins["led"], ("out", N_("LED")))
    mcu = b.mcu if b.mcu == "at32f403" else None
    return Variant(b.variant if b.variant is not None else -1, b.title, [b.name], pins, mcu)


def load_variants() -> list[Variant]:
    """Signatures from the board files; boards with the same pinout (stm32/gd32) share one line."""
    from . import boards as boardsmod
    out: dict[tuple, Variant] = {}
    for b in boardsmod.all_boards():
        if b.firmware != "foc":         # split boards: other GPIO registers, not compared yet
            continue
        v = _from_board(b)
        key = tuple(sorted(v.pins.items()))
        if key in out:
            out[key].boards.append(b.name)
        else:
            out[key] = v
    return list(out.values())


# match weight: outputs, analog and alternate functions are set up on purpose; "input" is the reset state.
# "latch" is an output that reads 1 while the board is on (else it would have turned off): it tells apart
# pinouts where the same pins swap roles (latch/buzzer).
# An expected input configured by the firmware as output/AF is a clear contradiction: weighted like an output.
WEIGHT = {"latch": 4, "out": 3, "analog": 2, "af": 1, "in": 1}


def mode_of(nib: int) -> str:
    mode, cnf = nib & 3, nib >> 2
    if mode == 0:
        return ("analog", "in", "in", "?")[cnf]
    return ("out", "out_od", "af", "af_od")[cnf]


@dataclass
class Board:
    regs: dict[str, int]
    pin_mode: dict[str, str] = field(default_factory=dict)
    adc_channels: set[int] = field(default_factory=set)

    def blank(self) -> bool:
        return all(self.regs.get(f"GPIO{p}_{r}") == RESET_CR for p in "ABC" for r in ("CRL", "CRH"))


def read_board() -> Board:
    body = "\n".join(f"try32 {k} 0x{a:08x}" for k, a in REGS.items())
    raw = ocd.run(body)
    regs = {k: int(raw[k], 16) for k in REGS if raw.get(k, "ERR") != "ERR"}
    b = Board(regs)
    for p in PORTS:
        for half, off in (("CRL", 0), ("CRH", 8)):
            v = regs.get(f"GPIO{p}_{half}")
            if v is None:
                continue
            for i in range(8):
                b.pin_mode[f"P{p}{off + i}"] = mode_of((v >> (4 * i)) & 0xF)
    for adc in ("ADC1", "ADC2", "ADC3"):
        if not regs.get(f"{adc}_CR2", 0) & 1:          # ADC not enabled
            continue
        sqr1, sqr2, sqr3 = (regs.get(f"{adc}_SQR{i}", 0) for i in (1, 2, 3))
        n = ((sqr1 >> 20) & 0xF) + 1
        seq = [(sqr3 >> (5 * i)) & 0x1F for i in range(6)] + [(sqr2 >> (5 * i)) & 0x1F for i in range(6)] + \
              [(sqr1 >> (5 * i)) & 0x1F for i in range(4)]
        b.adc_channels.update(seq[:n])
        jsqr = regs.get(f"{adc}_JSQR", 0)
        jl = ((jsqr >> 20) & 3) + 1
        b.adc_channels.update(((jsqr >> (5 * i)) & 0x1F) for i in range(4 - jl, 4))
    return b


def odr_bit(board: Board, pin: str) -> int | None:
    v = board.regs.get(f"GPIO{pin[1]}_ODR")
    return None if v is None else (v >> int(pin[2:])) & 1


def _matches(board: Board, pin: str, want: str) -> bool:
    got = board.pin_mode.get(pin)
    if want == "latch":
        return got in ("out", "out_od") and odr_bit(board, pin) == 1
    if want == "out":
        return got in ("out", "out_od")
    if want == "af":
        return got in ("af", "af_od")
    if want == "analog":
        # analog pin mode or the channel is in an ADC sequence
        ch = next((c for c, p in ADC_PIN.items() if p == pin), None)
        return got == "analog" or (ch is not None and ch in board.adc_channels)
    return got == "in"


def score(board: Board, var: Variant) -> tuple[float, list[tuple[str, str, str, bool]]]:
    total = got = 0
    rows = []
    for pin, (want, role) in var.pins.items():
        ok = _matches(board, pin, want)
        w = WEIGHT[want]
        if want == "in" and board.pin_mode.get(pin) not in ("in", None):
            w = WEIGHT["out"]
        total += w
        got += w if ok else 0
        rows.append((pin, role, want, ok))
    return got / total, rows


def identify(chip: Chip) -> int:
    if chip.core == "Cortex-M0":
        log.info(_("Cortex-M0 core: most likely a split board (Gen2, GD32F130/STM32F030 etc.).\n"
                   "hoverboard-firmware-hack-FOC does not fit it — see RoboDurden/Hoverboard-Firmware-Hack-Gen2.x."))
        return 1
    b = read_board()
    out = LOG_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}_identify_{chip.uid or 'nouid'}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"chip": chip.name, "uid": chip.uid, "regs": {k: f"0x{v:08x}" for k, v in b.regs.items()},
                               "adc_channels": sorted(b.adc_channels)}, indent=2), encoding="utf-8")
    log.debug(f"registers saved: {out}")

    if b.blank():
        log.info(_("All pins are in the reset state — no firmware running (the MCU is erased, or the board is held\n"
                   "on by the button without firmware). The pinout cannot be detected: running firmware is needed."))
        return 1

    tim_on = [t for t in ("TIM1", "TIM8") if b.regs.get(f"{t}_CR1", 0) & 1]
    log.info(_("PWM timers on: {timers};  ADC channels in use: {channels}\n").format(
        timers=", ".join(tim_on) or _("none"),
        channels=", ".join(f"{c}({ADC_PIN.get(c, '?')})" for c in sorted(b.adc_channels)) or _("none")))

    results = sorted(((score(b, v), v) for v in load_variants()), key=lambda x: -x[0][0])
    log.info(_("Match with known pinouts:"))
    for (s, _rows), v in results:
        note = ""
        if v.mcu and v.mcu != chip.family:
            note = _("  (pinout for another MCU)")
        log.info(f"  {'/'.join(v.boards):12} {s * 100:5.1f}%  {v.title}{note}")

    (best_s, rows), best = results[0]
    second = results[1][0][0]
    latch_ok = next(ok for pin, role, want, ok in rows if role == ROLE_LATCH)
    log.info(_("\nBoard {name} in detail:").format(name="/".join(best.boards)))
    for pin, role, want, ok in rows:
        if role in (ROLE_PWM, ROLE_PHASE):
            continue
        got = b.pin_mode.get(pin, "?")
        if want == "latch":
            want, got = "out=1", f"{got}={odr_bit(b, pin)}"
        log.info(_("  {mark} {pin:5} {role:13} expected {want:6} got {got}").format(
            mark="✔" if ok else "✘", pin=pin, role=_(role), want=want, got=got))
    pwm_ok = sum(ok for pin, role, want, ok in rows if role == ROLE_PWM)
    log.info(_("  PWM pins in alternate function mode: {ok}/{n}").format(ok=pwm_ok, n=len(PWM)))

    confident = best_s >= 0.9 and best_s - second >= 0.1 and latch_ok
    if confident and (not best.mcu or best.mcu == chip.family):
        boards = _(" or ").join(f"--board {x}" for x in best.boards)
        log.info(_("\nResult: {name} ({title}). Build: hoverflash.py build PROFILE {boards}\n"
                   "  On a new board run the motors first with the bench firmware (build bench + spin --search).").format(
            name="/".join(best.boards).upper(), title=best.title, boards=boards))
        return 0
    log.info(_("\nResult: the pinout does NOT confidently match any known one. Do not flash FOC\n"
               "until the pins are found. Candidates by pin setup:"))
    outs = [p for p, m in sorted(b.pin_mode.items()) if m in ("out", "out_od") and p not in PWM]
    ana = [p for p, m in sorted(b.pin_mode.items()) if m == "analog"]
    log.info(_("  outputs (latch, buzzer, LED): {outs}\n"
               "  analog (currents, battery):   {ana}\n"
               "  registers saved to {path}").format(outs=", ".join(outs) or "—", ana=", ".join(ana) or "—", path=out))
    log.info(_("  For a new board: hoverflash.py board new NAME --from CLOSEST latch=... buzzer=..."))
    return 2
