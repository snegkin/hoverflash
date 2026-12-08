"""Build the firmware for a profile in a temporary copy of the sources:
hoverboard-firmware-hack-FOC (single-board mainboards) or Hoverboard-Firmware-Hack-Gen2.x-GD32 (split boards)."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import FIRMWARE_DIR, log, tools
from . import boards as boardsmod
from . import ROOT
from .i18n import _
from .profiles import PROFILES, QUICK

# FOC is the foc/ submodule (fork with the board branches); --foc-dir or HOVERFLASH_FOC_DIR — another copy
DEFAULT_FOC_DIR = Path(os.environ.get("HOVERFLASH_FOC_DIR", ROOT / "foc"))
# Gen2.x is the gen2/ submodule (fork with the hoverflash branch); HOVERFLASH_GEN2_DIR — another copy
DEFAULT_GEN2_DIR = Path(os.environ.get("HOVERFLASH_GEN2_DIR", ROOT / "gen2"))
GEN2_SUBDIR = "HoverBoardGigaDevice"


class BuildError(Exception):
    pass


def _git(src: Path, *args: str) -> str:
    try:
        return subprocess.run(["git", "-C", str(src), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", check=True).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return ""


def set_define(text: str, name: str, value: str) -> tuple[str, int]:
    pat = re.compile(rf"^(\s*)(?://\s*)?#define\s+{re.escape(name)}\b[^\n]*$", re.M)
    repl = (lambda m: f"{m.group(1)}#define {name}" + (f" {value}" if value != "" else "") + "  // hoverflash")
    return pat.subn(repl, text)


def unset_define(text: str, name: str) -> tuple[str, int]:
    pat = re.compile(rf"^(\s*)#define\s+{re.escape(name)}\b([^\n]*)$", re.M)
    return pat.subn(lambda m: f"{m.group(1)}// #define {name}{m.group(2)}  // hoverflash: off", text)


def apply_config(cfg: str, variant: str, sets: dict, unsets: list) -> str:
    # the variant itself: all VARIANT_* in the selection block are commented out, the chosen one is passed with -D
    for name, value in sets.items():
        cfg, n = set_define(cfg, name, value)
        if n == 0:
            raise BuildError(_("config.h has no '#define {name}' — option not applied").format(name=name))
        log.debug(f"config: {name} = {value!r} ({n} places)")
    for name in unsets:
        cfg, n = unset_define(cfg, name)
        log.debug(f"config: {name} off ({n} places)")
    return cfg


def _release_commit(src: Path) -> str:
    """Release folders have no .git: the commit is written by scripts/build_release.py."""
    f = src / ".hoverflash-commit"
    return f.read_text(encoding="utf-8").strip() if f.exists() else ""


def _check_src(path: Path, marker: str, what: str, default: Path) -> None:
    if not (path / marker).is_file():
        raise BuildError(_("{what} sources not found: {path}").format(what=what, path=path)
                         + (" (git submodule update --init)" if path == default else ""))


def _make(src: Path, cmd: list[str]) -> None:
    log.debug("$ " + " ".join(cmd))
    make = tools.which("make")
    if not make:
        raise BuildError("make: " + tools.hint("make"))
    proc = subprocess.run([make, *cmd[1:]], cwd=src, capture_output=True, text=True, encoding="utf-8", errors="replace", env=tools.env())
    log.debug(proc.stdout[-4000:] + proc.stderr[-4000:])
    if proc.returncode != 0:
        errs = [l for l in (proc.stdout + proc.stderr).splitlines()
                if (" error" in l or "Error" in l) and "will always fail" not in l]
        raise BuildError(_("compilation failed:") + "\n  " + "\n  ".join(errs[:15]))


def _compile_foc(src: Path, brd, prof: dict, sets: dict, unsets: list, legacy_variant: bool, jobs: int) -> tuple[Path, Path]:
    cfg_path = src / "Inc" / "config.h"
    cfg_path.write_text(apply_config(cfg_path.read_text(encoding="utf-8"), prof["variant"], sets, unsets))
    if legacy_variant:
        board_def = f"-DBOARD_VARIANT={brd.variant}"
    else:
        (src / "Inc" / "board_custom.h").write_text(boardsmod.header(brd), encoding="utf-8")
        board_def = "-DBOARD_CUSTOM"
    _make(src, ["make", f"-j{jobs}", "BUILD_DIR=build", f"VARIANT={prof['variant']}",
                f"C_DEFS=-DUSE_HAL_DRIVER -DSTM32F103xE {board_def}"])
    return src / "build" / "hover.bin", src / "build" / "hover.elf"


GEN2_TARGETS = {1: "GD32F130", 2: "GD32F103", 3: "GD32E230"}     # Gen2.x TARGET -> Makefile output name


def _compile_gen2(src: Path, brd, sets: dict, unsets: list, jobs: int) -> tuple[Path, Path]:
    target, layout, sub = brd.gen2_layout()
    if target not in GEN2_TARGETS:
        raise BuildError(_("Gen2.x target {target} (layout {layout}) is not supported").format(target=target, layout=brd.layout))
    if not (src / "Inc" / "defines" / f"defines_2-{target}-{layout}.h").is_file():
        raise BuildError(_("Gen2.x has no layout {layout} (Inc/defines/defines_2-{t}-{l}.h)").format(
            layout=brd.layout, t=target, l=layout))
    # TARGET: the Makefile greps it from defines.h; LAYOUT[_SUB]: config.h
    dpath = src / "Inc" / "defines.h"
    dtext, n = re.subn(r"^(\s*)#define\s+TARGET\s+\d+", lambda m: f"{m.group(1)}#define TARGET {target}",
                       dpath.read_text(encoding="utf-8"), count=1, flags=re.M)
    if n != 1:
        raise BuildError(_("Gen2.x defines.h: no '#define TARGET' line"))
    dpath.write_text(dtext, encoding="utf-8")
    sets = dict(sets, LAYOUT=str(layout), **({"LAYOUT_SUB": str(sub)} if sub is not None else {}))
    if brd.features.get("buzzer_active"):
        sets.setdefault("BUZZER_ACTIVE", "")
    if brd.bat_set and "ADC_BATTERY_VOLT" not in sets:       # battery calibration of the board file
        sets["ADC_BATTERY_VOLT"] = f"{brd.bat_voltage / brd.bat_adc:.9f}"
    cfg_path = src / "Inc" / "config.h"
    cfg_path.write_text(apply_config(cfg_path.read_text(encoding="utf-8"), "", sets, unsets))
    _make(src, ["make", f"-j{jobs}"])
    name = GEN2_TARGETS[target]
    return src / "build" / f"{name}.bin", src / "build" / f"{name}.elf"


def build(profile: str, board: str, *, foc_dir: Path = DEFAULT_FOC_DIR, gen2_dir: Path | None = None,
          extra_set: dict | None = None, extra_unset: list | None = None, tag: str | None = None,
          jobs: int | None = None, legacy_variant: bool = False) -> Path:
    """Build firmware. The board comes from boards/<board>.toml.

    FOC boards: BOARD_CUSTOM and a generated board_custom.h; legacy_variant=True builds with the old
    BOARD_VARIANT from the board file (for comparison). Gen2 boards: Gen2.x with the layout of the board file."""
    if profile not in PROFILES:
        raise BuildError(_("unknown profile {name}; known: {known}").format(name=profile, known=", ".join(PROFILES)))
    try:
        brd = boardsmod.load(board)
    except boardsmod.BoardError as e:
        raise BuildError(str(e))
    prof = PROFILES[profile]
    fw = prof.get("firmware", "foc")
    if fw != brd.firmware:
        fit = [k for k, p in PROFILES.items() if p.get("firmware", "foc") == brd.firmware]
        raise BuildError(_("profile {profile} is for {fw} boards, board {board} needs {bfw}; profiles for it: {fit}").format(
            profile=profile, fw=fw, board=board, bfw=brd.firmware, fit=", ".join(fit)))
    if legacy_variant and brd.variant is None:
        raise BuildError(_("board {name} has no matching BOARD_VARIANT").format(name=board))
    gen2_dir = gen2_dir or DEFAULT_GEN2_DIR
    src_dir = foc_dir if fw == "foc" else gen2_dir
    if fw == "foc":
        _check_src(foc_dir, "Makefile", "FOC", ROOT / "foc")
    else:
        _check_src(gen2_dir, GEN2_SUBDIR + "/Makefile", "Gen2.x", ROOT / "gen2")
    if not tools.which("arm-none-eabi-gcc"):
        raise BuildError("arm-none-eabi-gcc: " + tools.hint("arm-none-eabi-gcc"))

    sets = dict(prof["set"], **(boardsmod.build_defines(brd) if fw == "foc" else {}), **(extra_set or {}))
    unsets = list(prof["unset"]) + list(extra_unset or [])

    commit = _git(src_dir, "rev-parse", "--short", "HEAD") or _release_commit(src_dir) or "unknown"
    dirty = bool(_git(src_dir, "status", "--porcelain", "--untracked-files=no"))
    name = f"{profile}_{board}" + (f"_{tag}" if tag else "")
    if fw == "foc":
        how = f"BOARD_VARIANT={brd.variant}" if legacy_variant else "BOARD_CUSTOM"
    else:
        how = _("Gen2.x layout {layout}").format(layout=brd.layout)
    log.info(_("Build: profile '{profile}' ({title})\n"
               "       board {board}: {board_title} ({how})\n"
               "       {fw} {src} @ {commit}{dirty}").format(
        profile=profile, title=_(prof["title"]), board=board, board_title=brd.title, how=how,
        fw="FOC" if fw == "foc" else "Gen2.x", src=src_dir, commit=commit,
        dirty=_(" (+ uncommitted changes)") if dirty else ""))

    jobs = jobs or os.cpu_count() or 2
    with tempfile.TemporaryDirectory(prefix="hoverflash-build-") as td:
        src = Path(td) / "src"
        if fw == "foc":
            shutil.copytree(foc_dir, src, ignore=shutil.ignore_patterns(".git", "build*", ".pio"))
            bin_path, elf_path = _compile_foc(src, brd, prof, sets, unsets, legacy_variant, jobs)
        else:
            shutil.copytree(gen2_dir / GEN2_SUBDIR, src, ignore=shutil.ignore_patterns(".git", "build", ".pio"))
            bin_path, elf_path = _compile_gen2(src, brd, sets, unsets, jobs)
        FIRMWARE_DIR.mkdir(parents=True, exist_ok=True)
        out_bin = FIRMWARE_DIR / f"{name}.bin"
        shutil.copy2(bin_path, out_bin)
        shutil.copy2(elf_path, FIRMWARE_DIR / f"{name}.elf")

    meta = {
        "profile": profile, "title": prof["title"], "wiring": prof["wiring"], "firmware": fw,
        "board": board, "board_file": boardsmod.dumps(brd),
        "set": sets, "unset": unsets, "src_dir": str(src_dir), "commit": commit, "dirty": dirty,
        "built": time.strftime("%Y-%m-%d %H:%M:%S"), "size": out_bin.stat().st_size,
        "sha256": hashlib.sha256(out_bin.read_bytes()).hexdigest(),
    }
    if fw == "foc":
        meta.update({"board_variant": brd.variant, "board_custom": not legacy_variant, "variant": prof["variant"],
                     "foc_dir": str(foc_dir), "foc_commit": commit, "foc_dirty": dirty})
    else:
        meta.update({"layout": brd.layout})
    (FIRMWARE_DIR / f"{name}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info(_("Done: {path} ({size} bytes)\n  Wiring: {wiring}").format(
        path=out_bin, size=meta["size"], wiring=_(prof["wiring"])))
    return out_bin


def list_profiles() -> str:
    lines = [_("Profiles:")]
    for k, p in PROFILES.items():
        lines.append(f"  {k:16} [{p.get('firmware', 'foc')}] {_(p['title'])}")
    lines.append(_("Boards (boards/*.toml):"))
    for b in boardsmod.all_boards():
        lines.append(f"  {b.name:16} [{b.firmware}] {b.title}")
    lines.append(_("Quick options: ") + ", ".join(f"--{k}" for k in QUICK))
    return "\n".join(lines)


def parse_quick(args) -> dict:
    out = {}
    for opt, (define, conv) in QUICK.items():
        v = getattr(args, opt, None)
        if v is None:
            continue
        if isinstance(conv, dict):
            out[define] = conv[v]
        else:
            out[define] = str(conv(v))
    return out
