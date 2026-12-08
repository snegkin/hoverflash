"""setup: a text menu to choose how the cart behaves (handles, brake, reverse, limits ...) for a board,
saved as setups/<name>.toml and built with `build --setup NAME`.

Only the options that exist for the board's firmware and the chosen handles are offered; the others are
listed with the reason. The menu reads/writes through the ask/say functions, so tests can script it.
"""

import re
import tomllib
from pathlib import Path

from . import ROOT
from . import boards as boardsmod
from . import options as opts
from .i18n import _
from .profiles import PROFILES

SETUPS_DIR = ROOT / "setups"


class SetupError(Exception):
    pass


# ----------------------------------------------------------------------------- files

def path_of(name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name or ""):
        raise SetupError(_("invalid setup name: {name!r}").format(name=name))
    return SETUPS_DIR / f"{name}.toml"


def names() -> list[str]:
    return sorted(p.stem for p in SETUPS_DIR.glob("*.toml")) if SETUPS_DIR.exists() else []


class Setup:
    def __init__(self, name: str, board: str, profile: str, values: dict | None = None):
        self.name, self.board, self.profile = name, board, profile
        self.brd = boardsmod.load(board)
        self.values = opts.defaults(self.brd.firmware, profile)
        self.values.update(values or {})

    @property
    def firmware(self) -> str:
        return self.brd.firmware

    def edits(self, build_profile: str) -> tuple[dict, list]:
        return opts.config_edits(self.firmware, self.profile, build_profile, self.values, self.brd)

    def build_profiles(self) -> list[str]:
        return opts.companions(self.profile)


def load(name: str) -> Setup:
    p = path_of(name)
    if not p.exists():
        raise SetupError(_("no setup {name} ({path}); known: {known}").format(name=name, path=p, known=", ".join(names()) or "—"))
    d = tomllib.loads(p.read_text(encoding="utf-8"))
    try:
        s = Setup(name, d["board"], d["profile"])
    except KeyError as e:
        raise SetupError(_("{path}: no '{key}'").format(path=p, key=e.args[0]))
    except boardsmod.BoardError as e:
        raise SetupError(str(e))
    if d["profile"] not in opts.handle_profiles(s.firmware):
        raise SetupError(_("{path}: profile {profile} does not fit board {board}").format(path=p, profile=d["profile"], board=s.board))
    for k, raw in d.get("options", {}).items():
        o = opts.BY_KEY.get(k)
        if o is None or s.firmware not in o.firmware:
            raise SetupError(_("{path}: unknown option {key}").format(path=p, key=k))
        try:
            s.values[k] = o.parse(raw)
        except ValueError:
            raise SetupError(_("{path}: {key} = {value!r} is not allowed").format(path=p, key=k, value=raw))
    return s


def dumps(s: Setup) -> str:
    out = [f"# hoverflash setup. Change: ./hoverflash.py setup {s.name}; build: ./hoverflash.py build --setup {s.name}",
           f'board = "{s.board}"', f'profile = "{s.profile}"', "", "[options]"]
    for o in opts.OPTIONS:
        if o.kind == "fixed" or o.key not in s.values:
            continue
        v = s.values[o.key]
        val = ("true" if v else "false") if o.kind == "bool" else (str(v) if o.kind == "int" else f'"{v}"')
        note = "" if opts.status(o, s.firmware, s.profile, s.values, s.brd) is None else "   # not used with this board/handles"
        out.append(f"{o.key:<16} = {val}{note}")
    return "\n".join(out) + "\n"


def save(s: Setup) -> Path:
    p = path_of(s.name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(dumps(s), encoding="utf-8")
    return p


# ----------------------------------------------------------------------------- menu

def fmt(o: opts.Option, v) -> str:
    if o.kind == "bool":
        return _("yes") if v else _("no")
    if o.kind == "int":
        return f"{v} {_(o.unit)}".rstrip()
    return _(o.label(v))


class Menu:
    def __init__(self, ask=input, say=print):
        self.ask, self.say = ask, say

    def pick(self, title: str, items: list[tuple[str, str]], current: str | None = None) -> str:
        """items: (value, shown text). Empty answer keeps current."""
        self.say(title)
        for i, (v, text) in enumerate(items, 1):
            self.say(f"  {i}. {text}" + ("  ←" if v == current else ""))
        while True:
            a = self.ask(_("number") + (_(" (Enter — keep)") if current is not None else "") + ": ").strip()
            if not a and current is not None:
                return current
            if a.isdigit() and 1 <= int(a) <= len(items):
                return items[int(a) - 1][0]
            self.say(_("  enter a number from 1 to {n}").format(n=len(items)))

    def number(self, o: opts.Option, current: int) -> int:
        while True:
            a = self.ask(_("{title}, {lo}–{hi}{unit} (Enter — keep {cur}): ").format(
                title=_(o.title), lo=o.lo, hi=o.hi, unit=f" {_(o.unit)}" if o.unit else "", cur=current)).strip()
            if not a:
                return current
            try:
                return o.parse(a)
            except ValueError:
                self.say(_("  a whole number from {lo} to {hi}").format(lo=o.lo, hi=o.hi))

    def choose_board(self, current: str | None = None) -> str:
        items = [(b.name, f"{b.name:10} [{b.firmware}] {b.title}") for b in boardsmod.all_boards()]
        return self.pick(_("Board:"), items, current)

    def choose_profile(self, firmware: str, current: str | None = None) -> str:
        prof = opts.handle_profiles(firmware)
        if len(prof) == 1:
            return prof[0]
        return self.pick(_("Handles:"), [(k, f"{k:14} {_(PROFILES[k]['title'])}") for k in prof], current)

    def change(self, s: Setup, o: opts.Option) -> None:
        cur = s.values.get(o.key, o.default)
        if o.help:
            self.say(_(o.help))
        if o.kind == "bool":
            s.values[o.key] = not cur
        elif o.kind == "int":
            s.values[o.key] = self.number(o, cur)
        elif o.kind == "choice":
            s.values[o.key] = self.pick(_(o.title) + ":", [(v, _(lab)) for v, lab in o.choices], cur)

    def show(self, s: Setup) -> list[opts.Option]:
        """Prints the setup; returns the options that can be changed, in menu order."""
        self.say("")
        self.say(_("Setup '{name}': board {board} [{fw}], handles {profile}").format(
            name=s.name, board=s.board, fw=s.firmware, profile=s.profile))
        self.say("  " + _(PROFILES[s.profile]["title"]))
        changeable, fixed, missing = [], [], []
        for o in opts.OPTIONS:
            why = opts.status(o, s.firmware, s.profile, s.values, s.brd)
            if why is not None:
                if s.firmware in o.firmware or s.firmware in o.listed:
                    missing.append((o, why))
            elif o.kind == "fixed":
                fixed.append(o)
            else:
                changeable.append(o)
        for i, o in enumerate(changeable, 1):
            self.say(f"  {i:2}. {_(o.title):<44} {fmt(o, s.values.get(o.key, o.default))}")
        for o in fixed:
            self.say(f"   ·  {_(o.title):<44} {fmt(o, o.default)}")
        if missing:
            self.say(_("  Not available here:"))
            for o, why in missing:
                self.say(f"   -  {_(o.title)}: {_(why)}")
        return changeable

    def run(self, name: str | None, build_fn=None) -> int:
        """Interactive loop. build_fn(setup) builds the firmware (None — no build item)."""
        if name and path_of(name).exists():
            s = load(name)
        else:
            board = self.choose_board()
            brd = boardsmod.load(board)
            profile = self.choose_profile(brd.firmware)
            if not name:
                a = self.ask(_("Setup name (Enter — {default}): ").format(default=board)).strip()
                name = a or board
                path_of(name)
            s = Setup(name, board, profile)
        while True:
            changeable = self.show(s)
            a = self.ask(_("number — change, b — board, h — handles, s — save, m — save and build, q — quit: ")).strip().lower()
            if a.isdigit() and 1 <= int(a) <= len(changeable):
                self.change(s, changeable[int(a) - 1])
            elif a == "b":
                board = self.choose_board(s.board)
                fw = boardsmod.load(board).firmware
                profile = s.profile if fw == s.firmware else self.choose_profile(fw)
                s = Setup(s.name, board, profile, {k: v for k, v in s.values.items()
                                                   if fw in opts.BY_KEY[k].firmware})
            elif a == "h":
                s.profile = self.choose_profile(s.firmware, s.profile)
            elif a in ("s", "m"):
                self.say(_("Saved: {path}").format(path=save(s)))
                if a == "m":
                    if build_fn is None:
                        return 0
                    return build_fn(s)
            elif a == "q":
                return 0
            else:
                self.say(_("  ?"))
