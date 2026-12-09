"""Behaviour options for the setup menu: what the handles, brake, reverse, limits etc. do.

Each option says which firmware family and which profiles it exists for, whether it makes sense with the
other choices (unavailable() returns the reason or None) and how it turns into config.h edits (defines()).
Options that do not apply are shown in the menu as unavailable with the reason, and are ignored by the build.
"""

from dataclasses import dataclass, field
from typing import Callable

from .i18n import N_
from .profiles import PROFILES

CART_PROFILES = ("hovercar", "hovercar-ebrake")      # FOC, two handles (brake + throttle)
FOC_HANDLE_PROFILES = CART_PROFILES + ("throttle-only",)


@dataclass
class Option:
    key: str
    title: str                                   # N_ — translated when shown
    kind: str                                    # choice | int | bool | fixed
    default: object = None
    help: str = ""                               # N_
    choices: list[tuple[str, str]] = field(default_factory=list)    # (value, label N_)
    lo: int = 0
    hi: int = 0
    unit: str = ""                               # N_
    firmware: tuple[str, ...] = ("foc",)
    profiles: tuple[str, ...] | None = None      # None — every profile of the firmware
    missing: str = ""                            # N_: why the option is absent where firmware/profile does not fit
    listed: tuple[str, ...] = ()                 # firmware families where it is listed as absent although not in them
    unavailable: Callable[[dict], str | None] = lambda sel: None    # sel: current values; reason (N_) or None
    board_check: Callable[[object], str | None] = lambda brd: None   # board file (boards.Board); reason (N_) or None
    defines: Callable[[object, dict], tuple[dict, list]] = lambda v, sel: ({}, [])

    def label(self, value) -> str:
        """Untranslated label of a value (choice label is an N_ string; numbers/bools are formatted by the caller)."""
        for v, lab in self.choices:
            if v == value:
                return lab
        return str(value)

    def parse(self, raw):
        """Value from a setup file / user input, checked."""
        if self.kind == "choice":
            if raw not in [v for v, _l in self.choices]:
                raise ValueError(raw)
            return raw
        if self.kind == "int":
            v = int(raw)
            if not self.lo <= v <= self.hi:
                raise ValueError(raw)
            return v
        if self.kind == "bool":
            if isinstance(raw, bool):
                return raw
            if str(raw).lower() in ("1", "true", "yes", "да", "on"):
                return True
            if str(raw).lower() in ("0", "false", "no", "нет", "off"):
                return False
            raise ValueError(raw)
        return self.default


def _flag(name: str):
    return lambda v, sel: ({name: ""}, []) if v else ({}, [name])


def _foc_mode(v, sel):
    """FOC: what happens when the throttle is released = control mode (+ electric brake)."""
    mode = {"brake": "VLT_MODE", "coast": "TRQ_MODE", "ebrake": "TRQ_MODE", "speed": "SPD_MODE"}[v]
    sets = {"CTRL_MOD_REQ": mode}
    if v == "ebrake":
        sets.update({"ELECTRIC_BRAKE_ENABLE": "", "ELECTRIC_BRAKE_MAX": str(sel.get("ebrake_strength", 100)),
                     "ELECTRIC_BRAKE_THRES": "120"})
        return sets, []
    return sets, ["ELECTRIC_BRAKE_ENABLE"]


POWER_CHOICES = [("button", N_("power button: on/off by the button, holds itself, turns off when idle")),
                 ("key", N_("ignition key instead of the button: on while the key is on, no self-hold"))]
POWER_HELP = N_("Ignition key: wire the key in place of the power button (it keeps the button contacts closed\n"
                "while on). The board holds its power as usual and watches the button input through the ADC: key off ->\n"
                "power-off melody and the board turns off (the motors coast). Low battery or overheating: the motors\n"
                "stop and the board beeps once a second until the key is turned off. No power-off when idle; handle\n"
                "calibration by the button is not available.")


def _key_input(brd):
    if brd is not None and getattr(brd, "pins", {}).get("button") not in ("PA0", "PA1", "PA2", "PA3"):
        return N_("the power button of this board is not on an ADC input (PA0-PA3), the key cannot be read")
    return None


def _key_off(sel):
    return N_("no power-off when idle with the ignition key") if sel.get("power", sel.get("g2_power")) == "key" else None


def _needs_foc_ctrl(sel):
    if sel.get("motor_ctrl", "foc") != "foc" and sel.get("release") in ("coast", "ebrake", "speed"):
        return N_("torque and speed modes work only with FOC motor control")
    return None


OPTIONS: list[Option] = [
    # ------------------------------------------------------------------ FOC: handles and driving
    Option("release", N_("When the throttle is released"), "choice", "brake",
           help=N_("What the cart does when you let go of the throttle."),
           choices=[("brake", N_("slows down by itself (like engine braking), VLT_MODE")),
                    ("coast", N_("rolls freely, TRQ_MODE")),
                    ("ebrake", N_("rolls with an adjustable electric brake, TRQ_MODE")),
                    ("speed", N_("throttle sets the speed, release = stop, SPD_MODE"))],
           profiles=FOC_HANDLE_PROFILES, missing=N_("needs a handle profile"),
           unavailable=_needs_foc_ctrl, defines=_foc_mode),
    Option("ebrake_strength", N_("Electric brake strength"), "int", 100, lo=10, hi=500,
           help=N_("Braking on a released throttle: 100 is gentle, 300 is strong."),
           profiles=FOC_HANDLE_PROFILES, missing=N_("needs a handle profile"),
           unavailable=lambda sel: None if sel.get("release") == "ebrake"
           else N_("only with 'rolls with an adjustable electric brake'")),
    Option("reverse", N_("Reverse"), "fixed", "double_brake",
           choices=[("double_brake", N_("double brake press at standstill (built into FOC HOVERCAR)"))],
           profiles=CART_PROFILES, missing=N_("needs the brake handle (hovercar profiles)")),
    Option("brake_handle", N_("Brake handle"), "fixed", "proportional",
           choices=[("proportional", N_("brakes in proportion to the press"))],
           profiles=CART_PROFILES, missing=N_("needs the brake handle (hovercar profiles)")),
    Option("hold", N_("Hold the cart at standstill"), "bool", False,
           help=N_("Keeps the wheels locked when stopped (on a slope too)."),
           profiles=FOC_HANDLE_PROFILES, missing=N_("needs a handle profile"),
           unavailable=lambda sel: N_("not with 'throttle sets the speed' and only with FOC motor control")
           if sel.get("release") == "speed" or sel.get("motor_ctrl", "foc") != "foc" else None,
           defines=_flag("STANDSTILL_HOLD_ENABLE")),
    Option("drive_modes", N_("Driving modes at power-on"), "bool", True,
           help=N_("Beginner / intermediate / advanced, chosen by the handles held while switching on: "
                   "nothing pressed — beginner (slow), brake — intermediate, brake + throttle — advanced."),
           profiles=CART_PROFILES, missing=N_("needs the brake handle (hovercar profiles)"),
           defines=_flag("MULTI_MODE_DRIVE")),
    Option("cruise", N_("Cruise control"), "fixed", "none", choices=[("none", N_("no"))],
           firmware=(), listed=("foc",), missing=N_("needs a sideboard with buttons, these boards have none")),
    Option("motor_ctrl", N_("Motor control"), "choice", "foc",
           choices=[("foc", N_("FOC: quiet, all modes")),
                    ("sin", N_("sinusoidal: voltage mode only")),
                    ("com", N_("block commutation: voltage mode only, loud"))],
           profiles=FOC_HANDLE_PROFILES, missing=N_("needs a handle profile"),
           defines=lambda v, sel: ({"CTRL_TYP_SEL": {"foc": "FOC_CTRL", "sin": "SIN_CTRL", "com": "COM_CTRL"}[v]}, [])),
    Option("field_weak", N_("Field weakening (more top speed, more current)"), "bool", False,
           profiles=FOC_HANDLE_PROFILES, missing=N_("needs a handle profile"),
           unavailable=lambda sel: N_("only with FOC motor control") if sel.get("motor_ctrl", "foc") != "foc" else None,
           defines=lambda v, sel: ({"FIELD_WEAK_ENA": "1" if v else "0"}, [])),
    # ------------------------------------------------------------------ FOC: limits and signals
    Option("imax", N_("Max motor current"), "int", 15, lo=1, hi=30, unit=N_("A"),
           profiles=FOC_HANDLE_PROFILES, missing=N_("the bench profile has its own 3 A"),
           defines=lambda v, sel: ({"I_MOT_MAX": str(v), "I_DC_MAX": str(v + 2)}, [])),
    Option("nmax", N_("Max motor speed"), "int", 1000, lo=10, hi=1500, unit=N_("rpm"),
           profiles=FOC_HANDLE_PROFILES, missing=N_("needs a handle profile"),
           defines=lambda v, sel: ({"N_MOT_MAX": str(v)}, [])),
    Option("cells", N_("Battery cells"), "int", 10, lo=6, hi=14,
           help=N_("10 = 36 V hoverboard battery, 12 = 43 V. Sets the low battery warnings and cut-off."),
           firmware=("foc", "gen2"),
           defines=lambda v, sel: ({"BAT_CELLS": str(v)}, [])),
    Option("beep_reverse", N_("Beep when driving backwards"), "bool", True,
           profiles=CART_PROFILES, missing=N_("needs the brake handle (hovercar profiles)"),
           defines=lambda v, sel: ({"BEEPS_BACKWARD": "1" if v else "0"}, [])),
    Option("power", N_("Power"), "choice", "button", help=POWER_HELP, choices=POWER_CHOICES,
           firmware=("foc",), profiles=FOC_HANDLE_PROFILES, missing=N_("needs a handle profile"), board_check=_key_input,
           defines=lambda v, sel: ({"POWER_KEY": ""}, []) if v == "key" else ({}, ["POWER_KEY"])),
    Option("inactivity", N_("Power off when idle"), "int", 8, lo=1, hi=60, unit=N_("min"),
           firmware=("foc",), profiles=FOC_HANDLE_PROFILES, missing=N_("needs a handle profile"), unavailable=_key_off,
           defines=lambda v, sel: ({"INACTIVITY_TIMEOUT": str(v)}, [])),
    # ------------------------------------------------------------------ Gen2.x split boards
    Option("g2_handles", N_("Handles"), "choice", "cart",
           choices=[("cart", N_("cart: brake (PA2) and throttle (PA3); reverse by a double brake press at standstill")),
                    ("speed_steer", N_("speed (PA2) and steering (PA3), as in Gen2.x"))],
           firmware=("gen2",), profiles=("gen2-master",), missing=N_("the handles are read by the master"),
           defines=lambda v, sel: ({"PILOT_CART": ""}, []) if v == "cart" else ({}, ["PILOT_CART"])),
    Option("g2_park_off", N_("Bridges off when parked"), "int", 10, lo=0, hi=600, unit=N_("s"),
           help=N_("Standing still with both handles released: after this time both bridges are switched off — "
                   "the idle current (~70 mA per board, warm heatsink) drops to ~0 and the wheels roll freely. "
                   "Any handle or the wheel starting to turn switches them on again. 0 = never."),
           firmware=("gen2",), profiles=("gen2-master",), missing=N_("set on the master"),
           unavailable=lambda sel: None if sel.get("g2_handles", "cart") == "cart" else N_("only with the cart handles"),
           defines=lambda v, sel: ({"CART_IDLE_OFF_MS": str(v * 1000)}, [])),
    Option("g2_motor", N_("Motor control"), "choice", "sine",
           choices=[("sine", N_("sinusoidal: quiet")), ("bc", N_("block commutation: louder"))],
           firmware=("gen2",),
           defines=lambda v, sel: ({"BLDC_SINE": ""}, ["BLDC_BC"]) if v == "sine" else ({"BLDC_BC": ""}, ["BLDC_SINE"])),
    Option("g2_drive", N_("The speed handle sets"), "choice", "pwm",
           choices=[("pwm", N_("voltage (PWM): like a throttle")), ("speed", N_("speed: needs tuned PID"))],
           firmware=("gen2",), profiles=("gen2-master",), missing=N_("set on the master"),
           defines=lambda v, sel: ({"DRIVING_MODE": "0" if v == "pwm" else "1"}, [])),
    Option("g2_beep_reverse", N_("Beep when driving backwards"), "bool", True,
           firmware=("gen2",), profiles=("gen2-master",), missing=N_("set on the master"),
           defines=_flag("BEEP_BACKWARDS")),
    Option("g2_low_shutoff", N_("Power off on an empty battery"), "bool", False,
           firmware=("gen2",), defines=_flag("BATTERY_LOW_SHUTOFF")),
    Option("g2_dc_limit", N_("DC current limit per board"), "int", 15, lo=1, hi=30, unit=N_("A"),
           firmware=("gen2",), defines=lambda v, sel: ({"DC_CUR_LIMIT": str(v)}, [])),
    Option("g2_power", N_("Power"), "choice", "button", help=POWER_HELP, choices=POWER_CHOICES,
           firmware=("gen2",),          # both boards: the key must power the master and the slave
           defines=lambda v, sel: ({"POWER_KEY": ""}, []) if v == "key" else ({}, ["POWER_KEY"])),
    Option("g2_inactivity", N_("Power off when idle"), "int", 8, lo=1, hi=60, unit=N_("min"),
           firmware=("gen2",), profiles=("gen2-master",), missing=N_("set on the master"), unavailable=_key_off,
           defines=lambda v, sel: ({"INACTIVITY_TIMEOUT": str(v)}, [])),
]
BY_KEY = {o.key: o for o in OPTIONS}


def handle_profiles(firmware: str) -> list[str]:
    """Profiles the setup menu offers for a firmware (gen2: the master; the slave is built with it)."""
    return [k for k, p in PROFILES.items()
            if p.get("firmware", "foc") == firmware and not p.get("pair_of") and p.get("menu", True)]


def companions(profile: str) -> list[str]:
    """Profiles built together with this one (Gen2.x: master + slave)."""
    return [profile] + [k for k, p in PROFILES.items() if p.get("pair_of") == profile]


def status(opt: Option, firmware: str, profile: str, sel: dict, brd=None) -> str | None:
    """None if the option applies, else the reason (N_ string). brd: the board file, when known."""
    if firmware not in opt.firmware:
        return opt.missing or N_("not in this firmware")
    if opt.profiles is not None and profile not in opt.profiles:
        return opt.missing or N_("not with these handles")
    return opt.board_check(brd) or opt.unavailable(sel)


def defaults(firmware: str, profile: str) -> dict:
    return {o.key: o.default for o in OPTIONS if firmware in o.firmware}


def config_edits(firmware: str, menu_profile: str, build_profile: str, sel: dict, brd=None) -> tuple[dict, list]:
    """config.h edits for one firmware build. menu_profile decides what applies (master for a pair);
    options limited to other profiles (e.g. master only) are skipped for build_profile."""
    sets: dict = {}
    unsets: list = []
    for o in OPTIONS:
        if o.kind == "fixed" or status(o, firmware, menu_profile, sel, brd) is not None:
            continue
        if build_profile != menu_profile and o.profiles is not None:
            continue                                   # companion (slave): only options without a profile limit
        s, u = o.defines(sel.get(o.key, o.default), sel)
        sets.update(s)
        unsets += [n for n in u if n not in s]
    return sets, unsets
