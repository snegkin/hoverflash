"""Board descriptions (boards/<name>.toml) and board_custom.h generation for FOC (BOARD_CUSTOM).

Two firmware families: "foc" — single-board mainboards (STM32F103/GD32F103/AT32F403) with
hoverboard-firmware-hack-FOC, described pin by pin here; "gen2" — split boards (one board per motor,
GD32F130 & co) with Hoverboard-Firmware-Hack-Gen2.x-GD32, whose pinouts live in the firmware itself
(Inc/defines/defines_2-T-L.h): the board file only names the layout.

The board file is the single source of the pinout: build, test/monitor (latch, button),
identify (pin signature), spin --save and calibrate-battery read/write it.
The files are written in English regardless of the interface language (comments are static).
"""

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import ROOT
from .i18n import N_, _

BOARDS_DIR = ROOT / "boards"
PIN_RE = re.compile(r"^P([A-E])(\d{1,2})$")
LAYOUT_RE = re.compile(r"^2\.(\d+)\.(\d+)(?:\.(\d+))?$")    # Gen2.x layout: 2.TARGET.LAYOUT[.SUB]
FIRMWARES = ("foc", "gen2")
# ADC channel by pin (STM32F103/GD32F103/AT32F403, 64-pin package)
ADC_CHANNEL = {**{f"PA{i}": i for i in range(8)}, "PB0": 8, "PB1": 9, **{f"PC{i}": 10 + i for i in range(6)}}

# PWM and phase current sensing are the same on all known single-board mainboards (TIM8 left bridge, TIM1 right)
STD_TIMERS = """\
#define LEFT_TIM TIM8
#define LEFT_TIM_U CCR1
#define LEFT_TIM_UH_PIN GPIO_PIN_6
#define LEFT_TIM_UH_PORT GPIOC
#define LEFT_TIM_UL_PIN GPIO_PIN_7
#define LEFT_TIM_UL_PORT GPIOA
#define LEFT_TIM_V CCR2
#define LEFT_TIM_VH_PIN GPIO_PIN_7
#define LEFT_TIM_VH_PORT GPIOC
#define LEFT_TIM_VL_PIN GPIO_PIN_0
#define LEFT_TIM_VL_PORT GPIOB
#define LEFT_TIM_W CCR3
#define LEFT_TIM_WH_PIN GPIO_PIN_8
#define LEFT_TIM_WH_PORT GPIOC
#define LEFT_TIM_WL_PIN GPIO_PIN_1
#define LEFT_TIM_WL_PORT GPIOB

#define RIGHT_TIM TIM1
#define RIGHT_TIM_U CCR1
#define RIGHT_TIM_UH_PIN GPIO_PIN_8
#define RIGHT_TIM_UH_PORT GPIOA
#define RIGHT_TIM_UL_PIN GPIO_PIN_13
#define RIGHT_TIM_UL_PORT GPIOB
#define RIGHT_TIM_V CCR2
#define RIGHT_TIM_VH_PIN GPIO_PIN_9
#define RIGHT_TIM_VH_PORT GPIOA
#define RIGHT_TIM_VL_PIN GPIO_PIN_14
#define RIGHT_TIM_VL_PORT GPIOB
#define RIGHT_TIM_W CCR3
#define RIGHT_TIM_WH_PIN GPIO_PIN_10
#define RIGHT_TIM_WH_PORT GPIOA
#define RIGHT_TIM_WL_PIN GPIO_PIN_15
#define RIGHT_TIM_WL_PORT GPIOB

#define LEFT_U_CUR_PIN GPIO_PIN_0
#define LEFT_V_CUR_PIN GPIO_PIN_3
#define LEFT_U_CUR_PORT GPIOA
#define LEFT_V_CUR_PORT GPIOC
#define RIGHT_U_CUR_PIN GPIO_PIN_4
#define RIGHT_V_CUR_PIN GPIO_PIN_5
#define RIGHT_U_CUR_PORT GPIOC
#define RIGHT_V_CUR_PORT GPIOC
#define ADC_CH_RLA              ADC_CHANNEL_0
#define ADC_CH_RLB              ADC_CHANNEL_13
#define ADC_CH_RRB              ADC_CHANNEL_14
#define ADC_CH_RRC              ADC_CHANNEL_15
"""

PIN_FIELDS = {          # key in [pins] -> (purpose, needs an ADC channel)
    "latch": (N_("power latch (output, 1 = hold)"), False),
    "button": (N_("power button (input, 1 = pressed)"), False),
    "buzzer": (N_("buzzer (output)"), False),
    "led": (N_("LED (output; if none, any free pin)"), False),
    "charger": (N_("charger input (pulled up)"), False),
    "vbat": (N_("battery voltage (ADC)"), True),
    "dc_left": (N_("left bridge DC link current (ADC)"), True),
    "dc_right": (N_("right bridge DC link current (ADC)"), True),
}
FEATURES = {
    "nojtag": ("BOARD_NOJTAG", N_("JTAG pins (PA15, PB3, PB4) as plain GPIO, SWD kept")),
    "buzzer_active": ("BOARD_BUZZER_ACTIVE", N_("active buzzer (own oscillator): drive a level, not a square wave")),
    "cur_calib_zero_vector": ("BOARD_CUR_CALIB_ZERO_VECTOR",
                              N_("calibrate current offsets with the bridge on (AT32: phantom current otherwise)")),
}


class BoardError(Exception):
    pass


@dataclass
class Board:
    name: str
    title: str
    pins: dict[str, str] = field(default_factory=dict)
    hall_left: list[str] = field(default_factory=list)    # U, V, W for the left bridge (TIM8)
    hall_right: list[str] = field(default_factory=list)   # U, V, W for the right bridge (TIM1)
    features: dict[str, bool] = field(default_factory=dict)
    bat_voltage: float = 39.70           # calibration: voltage, V
    bat_adc: int = 1492                  # ... and the ADC reading at it
    bat_set: bool = True                 # gen2: calibrated (else Gen2.x's own ADC_BATTERY_VOLT is used)
    invert_left: bool = False
    invert_right: bool = False
    mcu: str = ""                        # stm32f1 / gd32f1 / at32f403 — for hints
    variant: int | None = None           # matching FOC BOARD_VARIANT (for comparison)
    notes: str = ""
    firmware: str = "foc"                # foc / gen2
    layout: str = ""                     # gen2: layout like 2.1.1 (TARGET 1 = GD32F130, LAYOUT 1)
    path: Path | None = None

    def gen2_layout(self) -> tuple[int, int, int | None]:
        """(TARGET, LAYOUT, LAYOUT_SUB or None) of a gen2 board."""
        m = LAYOUT_RE.match(self.layout or "")
        if not m:
            raise BoardError(_("{board}: layout '{layout}' is not a Gen2.x layout like 2.1.1").format(board=self.name, layout=self.layout))
        return int(m.group(1)), int(m.group(2)), (int(m.group(3)) if m.group(3) else None)

    # --- validation
    def validate(self) -> None:
        if self.firmware not in FIRMWARES:
            raise BoardError(_("{board}: unknown firmware '{fw}'; known: {known}").format(board=self.name, fw=self.firmware, known=", ".join(FIRMWARES)))
        if self.firmware == "gen2":
            self.gen2_layout()
            return
        def pin(p, what):
            if not PIN_RE.match(p or ""):
                raise BoardError(_("{board}: {what}: '{pin}' is not a pin like PA5/PC13").format(board=self.name, what=what, pin=p))
        for k in PIN_FIELDS:
            if k not in self.pins:
                raise BoardError(_("{board}: pin pins.{key} is not set ({what})").format(board=self.name, key=k, what=_(PIN_FIELDS[k][0])))
            pin(self.pins[k], f"pins.{k}")
            if PIN_FIELDS[k][1] and self.pins[k] not in ADC_CHANNEL:
                raise BoardError(_("{board}: pins.{key} = {pin} — this pin has no ADC channel").format(board=self.name, key=k, pin=self.pins[k]))
        for side, h in (("hall_left", self.hall_left), ("hall_right", self.hall_right)):
            if len(h) != 3:
                raise BoardError(_("{board}: {side} needs three pins U, V, W").format(board=self.name, side=side))
            for p in h:
                pin(p, side)
        used = {}
        for k, p in [*self.pins.items(), *(("hall_left", p) for p in self.hall_left),
                     *(("hall_right", p) for p in self.hall_right)]:
            if p in used and k not in ("led",):
                raise BoardError(_("{board}: pin {pin} is used twice: {a} and {b}").format(board=self.name, pin=p, a=used[p], b=k))
            used[p] = k
        for f in self.features:
            if f not in FEATURES:
                raise BoardError(_("{board}: unknown feature features.{name}; known: {known}").format(board=self.name, name=f, known=", ".join(FEATURES)))

    def latch(self) -> tuple[str, int]:
        m = PIN_RE.match(self.pins["latch"])
        return m.group(1), int(m.group(2))

    def button(self) -> tuple[str, int]:
        m = PIN_RE.match(self.pins["button"])
        return m.group(1), int(m.group(2))


# ----------------------------------------------------------------------------- files

def path_of(name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        raise BoardError(_("invalid board name: {name!r}").format(name=name))
    return BOARDS_DIR / f"{name}.toml"


def load(name: str) -> Board:
    p = path_of(name)
    if not p.exists():
        raise BoardError(_("no board description {name} ({path}); known: {known}").format(name=name, path=p, known=", ".join(names()) or "—"))
    d = tomllib.loads(p.read_text(encoding="utf-8"))
    pins = dict(d.get("pins", {}))
    hl, hr = pins.pop("hall_left", []), pins.pop("hall_right", [])
    b = Board(name=name, title=d.get("title", name), pins=pins, hall_left=list(hl), hall_right=list(hr),
              features={k: bool(v) for k, v in d.get("features", {}).items()},
              bat_voltage=float(d.get("battery", {}).get("calib_voltage", 39.70)),
              bat_adc=int(d.get("battery", {}).get("calib_adc", 1492)),
              bat_set="battery" in d or d.get("firmware", "foc") != "gen2",
              invert_left=bool(d.get("drive", {}).get("invert_left", False)),
              invert_right=bool(d.get("drive", {}).get("invert_right", False)),
              mcu=d.get("mcu", ""), variant=d.get("variant"), notes=d.get("notes", ""),
              firmware=d.get("firmware", "foc"), layout=str(d.get("layout", "")), path=p)
    b.validate()
    return b


def names() -> list[str]:
    return sorted(p.stem for p in BOARDS_DIR.glob("*.toml")) if BOARDS_DIR.exists() else []


def all_boards() -> list[Board]:
    return [load(n) for n in names()]


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def dumps(b: Board) -> str:
    if b.firmware == "gen2":
        out = [f"# Board description for hoverflash (Gen2.x split board). Edit: hoverflash.py board set {b.name} ...",
               f"title = {_q(b.title)}", f"mcu = {_q(b.mcu)}", 'firmware = "gen2"   # Hoverboard-Firmware-Hack-Gen2.x-GD32',
               f"layout = {_q(b.layout)}   # Gen2.x layout 2.TARGET.LAYOUT: the pins are in its Inc/defines/defines_2-T-L.h"]
        if b.notes:
            out.append(f"notes = {_q(b.notes)}")
        if b.features.get("buzzer_active"):
            out.append("\n[features]")
            out.append("buzzer_active = true   # the buzzer beeps by itself on DC: switched on/off (Gen2.x BUZZER_ACTIVE)")
        if b.bat_set:
            out.append("\n[battery]   # calibration: hoverflash.py calibrate-battery --volts V (ADC_BATTERY_VOLT = V / ADC)")
            out.append(f"calib_voltage = {b.bat_voltage:.2f}")
            out.append(f"calib_adc     = {b.bat_adc}")
        return "\n".join(out) + "\n"
    out = [f"# Board description for hoverflash (FOC build with BOARD_CUSTOM). Edit: hoverflash.py board set {b.name} ...",
           f"title = {_q(b.title)}", f"mcu = {_q(b.mcu)}"]
    if b.variant is not None:
        out.append(f"variant = {b.variant}   # matching FOC BOARD_VARIANT (build comparison)")
    if b.notes:
        out.append(f"notes = {_q(b.notes)}")
    out.append("\n[pins]")
    for k, (what, _adc) in PIN_FIELDS.items():
        out.append(f"{k:<10} = {_q(b.pins[k]):<8}  # {what}")
    out.append(f"hall_left  = [{', '.join(_q(p) for p in b.hall_left)}]   # U, V, W — left bridge (TIM8)")
    out.append(f"hall_right = [{', '.join(_q(p) for p in b.hall_right)}]   # U, V, W — right bridge (TIM1)")
    out.append("\n[features]")
    for k, (_m, what) in FEATURES.items():
        out.append(f"{k:<22} = {'true' if b.features.get(k) else 'false'}   # {what}")
    out.append("\n[battery]   # calibration: hoverflash.py calibrate-battery --volts V")
    out.append(f"calib_voltage = {b.bat_voltage:.2f}")
    out.append(f"calib_adc     = {b.bat_adc}")
    out.append("\n[drive]     # direction: forward throttle turns the left wheel counter-clockwise seen from outside, the right one clockwise")
    out.append(f"invert_left  = {'true' if b.invert_left else 'false'}")
    out.append(f"invert_right = {'true' if b.invert_right else 'false'}")
    return "\n".join(out) + "\n"


def save(b: Board) -> Path:
    b.validate()
    p = path_of(b.name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(dumps(b), encoding="utf-8")
    b.path = p
    return p


# ----------------------------------------------------------------------------- editing

def set_value(b: Board, key: str, value: str) -> None:
    """key: latch / pins.latch / hall_left / features.nojtag / battery.calib_adc / invert_left / title ..."""
    k = key.split(".")[-1]
    if b.firmware == "gen2" and k not in ("title", "mcu", "notes", "layout", "calib_voltage", "bat_voltage",
                                          "calib_adc", "bat_adc", "buzzer_active"):
        raise BoardError(_("{board}: a Gen2.x board has only title, mcu, notes and layout; its pins are in the firmware").format(board=b.name))

    def boolean(v):
        if v.lower() in ("1", "true", "yes", "да", "on"):
            return True
        if v.lower() in ("0", "false", "no", "нет", "off"):
            return False
        raise BoardError(_("{key}: true/false expected, got {value!r}").format(key=key, value=v))

    if k in PIN_FIELDS:
        b.pins[k] = value.upper()
    elif k in ("hall_left", "hall_right"):
        pins = [p.strip().upper() for p in value.replace(" ", ",").split(",") if p.strip()]
        setattr(b, k, pins)
    elif k in FEATURES:
        b.features[k] = boolean(value)
    elif k in ("calib_voltage", "bat_voltage"):
        b.bat_voltage, b.bat_set = float(value), True
    elif k in ("calib_adc", "bat_adc"):
        b.bat_adc, b.bat_set = int(value), True
    elif k in ("invert_left", "invert_right"):
        setattr(b, k, boolean(value))
    elif k in ("title", "mcu", "notes", "layout"):
        setattr(b, k, value)
    else:
        raise BoardError(_("unknown parameter {key}; known: {known}").format(key=key, known=", ".join(
            [*PIN_FIELDS, "hall_left", "hall_right", *FEATURES, "calib_voltage", "calib_adc", "invert_left",
             "invert_right", "title", "mcu", "notes"])))
    b.validate()


# ----------------------------------------------------------------------------- generation

def _pin(prefix: str, p: str) -> str:
    m = PIN_RE.match(p)
    return f"#define {prefix}_PIN GPIO_PIN_{int(m.group(2))}\n#define {prefix}_PORT GPIO{m.group(1)}\n"


def header(b: Board) -> str:
    b.validate()
    if b.firmware != "foc":
        raise BoardError(_("{board}: board_custom.h is only for FOC boards").format(board=b.name))
    h = [f"// Generated by hoverflash from boards/{b.name}.toml — do not edit, edit the board file instead.",
         f"// {b.title}", "#ifndef BOARD_CUSTOM_H", "#define BOARD_CUSTOM_H", ""]
    for i, c in enumerate("UVW"):
        h.append(_pin(f"LEFT_HALL_{c}", b.hall_left[i]))
    for i, c in enumerate("UVW"):
        h.append(_pin(f"RIGHT_HALL_{c}", b.hall_right[i]))
    h.append(STD_TIMERS)
    h.append(_pin("LEFT_DC_CUR", b.pins["dc_left"]))
    h.append(_pin("RIGHT_DC_CUR", b.pins["dc_right"]))
    h.append(_pin("DCLINK", b.pins["vbat"]))
    h.append(_pin("LED", b.pins["led"]))
    h.append(_pin("BUZZER", b.pins["buzzer"]))
    h.append(_pin("OFF", b.pins["latch"]))
    h.append(_pin("BUTTON", b.pins["button"]))
    h.append(_pin("CHARGER", b.pins["charger"]))
    h.append(f"#define ADC_CH_DCR              ADC_CHANNEL_{ADC_CHANNEL[b.pins['dc_right']]}")
    h.append(f"#define ADC_CH_DCL              ADC_CHANNEL_{ADC_CHANNEL[b.pins['dc_left']]}")
    h.append(f"#define ADC_CH_VBAT             ADC_CHANNEL_{ADC_CHANNEL[b.pins['vbat']]}")
    if b.pins["button"] in ("PA0", "PA1", "PA2", "PA3"):     # ADC123_IN0..3: ADC3 can read the key (POWER_KEY)
        h.append(f"#define BUTTON_ADC_CH           ADC_CHANNEL_{ADC_CHANNEL[b.pins['button']]}")
    h.append("")
    for k, (macro, what) in FEATURES.items():
        if b.features.get(k):
            h.append(f"#define {macro} 1   // {what}")
    h.append("")
    h.append(f"#define BAT_CALIB_REAL_VOLTAGE  {round(b.bat_voltage * 100)}")
    h.append(f"#define BAT_CALIB_ADC           {b.bat_adc}")
    h.append("\n#endif")
    return "\n".join(h) + "\n"


def build_defines(b: Board) -> dict[str, str]:
    """config.h edits defined by the board (wheel direction)."""
    sets = {}
    if b.invert_left:
        sets["INVERT_L_DIRECTION"] = ""
    if b.invert_right:
        sets["INVERT_R_DIRECTION"] = ""
    return sets


def apply_hall_search(b: Board, side: int, perm: tuple[int, int, int], swap: bool) -> list[str]:
    """Store the hall order found by the search. side 0 — left bridge, 1 — right.

    Mirrors the firmware logic (BENCH_CMD): with swap the bridge takes the other connector's triple;
    perm[i] is the index in that triple for U, V, W. Returns a description of the changes.
    """
    own, other = (b.hall_left, b.hall_right) if side == 0 else (b.hall_right, b.hall_left)
    src = other if swap else own
    new = [src[perm[0]], src[perm[1]], src[perm[2]]]
    changes = []
    if swap:
        # connectors swapped: the other bridge gets this one's former triple (check its order separately)
        if side == 0:
            b.hall_left, b.hall_right = new, list(own)
        else:
            b.hall_right, b.hall_left = new, list(own)
        changes.append(_("hall connectors swapped between the bridges — check the other motor separately (spin --search)"))
    elif side == 0:
        b.hall_left = new
    else:
        b.hall_right = new
    changes.append(_("{bridge}: U, V, W = {pins}").format(bridge=_("left bridge") if side == 0 else _("right bridge"), pins=", ".join(new)))
    b.validate()
    return changes
