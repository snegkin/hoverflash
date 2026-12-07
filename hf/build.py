"""Build hoverboard-firmware-hack-FOC for a profile in a temporary copy of the sources."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import FIRMWARE_DIR, log
from . import boards as boardsmod
from . import ROOT
from .i18n import _
from .profiles import PROFILES, QUICK

# FOC is the foc/ submodule (fork with the board branches); --foc-dir or HOVERFLASH_FOC_DIR — another copy
DEFAULT_FOC_DIR = Path(os.environ.get("HOVERFLASH_FOC_DIR", ROOT / "foc"))


class BuildError(Exception):
    pass


def _git(src: Path, *args: str) -> str:
    try:
        return subprocess.run(["git", "-C", str(src), *args], capture_output=True, text=True, check=True).stdout.strip()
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


def build(profile: str, board: str, *, foc_dir: Path = DEFAULT_FOC_DIR, extra_set: dict | None = None,
          extra_unset: list | None = None, tag: str | None = None, jobs: int | None = None,
          legacy_variant: bool = False) -> Path:
    """Build firmware. The board comes from boards/<board>.toml (FOC with BOARD_CUSTOM and a generated
    board_custom.h); legacy_variant=True builds with the old BOARD_VARIANT from the board file (for comparison)."""
    if profile not in PROFILES:
        raise BuildError(_("unknown profile {name}; known: {known}").format(name=profile, known=", ".join(PROFILES)))
    try:
        brd = boardsmod.load(board)
    except boardsmod.BoardError as e:
        raise BuildError(str(e))
    if legacy_variant and brd.variant is None:
        raise BuildError(_("board {name} has no matching BOARD_VARIANT").format(name=board))
    if not (foc_dir / "Makefile").is_file():
        raise BuildError(_("FOC sources not found: {path}").format(path=foc_dir)
                         + (" (git submodule update --init)" if foc_dir == ROOT / "foc" else ""))
    if not shutil.which("arm-none-eabi-gcc"):
        raise BuildError(_("no arm-none-eabi-gcc compiler (sudo apt install gcc-arm-none-eabi)"))

    prof = PROFILES[profile]
    sets = dict(prof["set"], **boardsmod.build_defines(brd), **(extra_set or {}))
    unsets = list(prof["unset"]) + list(extra_unset or [])

    commit = _git(foc_dir, "rev-parse", "--short", "HEAD") or "unknown"
    dirty = bool(_git(foc_dir, "status", "--porcelain", "--untracked-files=no"))
    name = f"{profile}_{board}" + (f"_{tag}" if tag else "")
    log.info(_("Build: profile '{profile}' ({title})\n"
               "       board {board}: {board_title} ({how})\n"
               "       FOC {foc} @ {commit}{dirty}").format(
        profile=profile, title=_(prof["title"]), board=board, board_title=brd.title,
        how=f"BOARD_VARIANT={brd.variant}" if legacy_variant else "BOARD_CUSTOM",
        foc=foc_dir, commit=commit, dirty=_(" (+ uncommitted changes)") if dirty else ""))

    with tempfile.TemporaryDirectory(prefix="hoverflash-build-") as td:
        src = Path(td) / "src"
        shutil.copytree(foc_dir, src, ignore=shutil.ignore_patterns(".git", "build*", ".pio"))
        cfg_path = src / "Inc" / "config.h"
        cfg_path.write_text(apply_config(cfg_path.read_text(), prof["variant"], sets, unsets))
        if legacy_variant:
            board_def = f"-DBOARD_VARIANT={brd.variant}"
        else:
            (src / "Inc" / "board_custom.h").write_text(boardsmod.header(brd))
            board_def = "-DBOARD_CUSTOM"
        cmd = ["make", f"-j{jobs or os.cpu_count() or 2}", "BUILD_DIR=build", f"VARIANT={prof['variant']}",
               f"C_DEFS=-DUSE_HAL_DRIVER -DSTM32F103xE {board_def}"]
        log.debug("$ " + " ".join(cmd))
        proc = subprocess.run(cmd, cwd=src, capture_output=True, text=True)
        log.debug(proc.stdout[-4000:] + proc.stderr[-4000:])
        if proc.returncode != 0:
            errs = [l for l in (proc.stdout + proc.stderr).splitlines() if " error" in l or "Error" in l]
            raise BuildError(_("compilation failed:") + "\n  " + "\n  ".join(errs[:15]))
        FIRMWARE_DIR.mkdir(parents=True, exist_ok=True)
        out_bin = FIRMWARE_DIR / f"{name}.bin"
        shutil.copy2(src / "build" / "hover.bin", out_bin)
        shutil.copy2(src / "build" / "hover.elf", FIRMWARE_DIR / f"{name}.elf")

    meta = {
        "profile": profile, "title": prof["title"], "wiring": prof["wiring"],
        "board": board, "board_variant": brd.variant, "board_custom": not legacy_variant,
        "board_file": boardsmod.dumps(brd), "variant": prof["variant"],
        "set": sets, "unset": unsets, "foc_dir": str(foc_dir), "foc_commit": commit, "foc_dirty": dirty,
        "built": time.strftime("%Y-%m-%d %H:%M:%S"), "size": out_bin.stat().st_size,
        "sha256": hashlib.sha256(out_bin.read_bytes()).hexdigest(),
    }
    (FIRMWARE_DIR / f"{name}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    log.info(_("Done: {path} ({size} bytes)\n  Wiring: {wiring}").format(
        path=out_bin, size=meta["size"], wiring=_(prof["wiring"])))
    return out_bin


def list_profiles() -> str:
    lines = [_("Profiles:")]
    for k, p in PROFILES.items():
        lines.append(f"  {k:16} {_(p['title'])}")
    lines.append(_("Boards (boards/*.toml):"))
    for b in boardsmod.all_boards():
        lines.append(f"  {b.name:16} {b.title}")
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
