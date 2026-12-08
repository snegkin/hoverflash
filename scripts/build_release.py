#!/usr/bin/env python3
"""Build a release folder and archive for this OS: hoverflash executable (PyInstaller, Python inside),
board files, FOC and Gen2.x sources, prebuilt firmware for every board with default settings, xPack openocd.

    python3 scripts/build_release.py --version v0.1.0      # -> dist/hoverflash-v0.1.0-linux-x64.tar.gz

Needs: pip install pyinstaller; the compiler comes from `hoverflash tools install` (xPack, same as users get).
Used by .github/workflows/release.yml; runs locally too.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from hf import i18n  # noqa: E402

i18n.setup("en")
from hf import boards, build, tools  # noqa: E402
from hf.options import handle_profiles  # noqa: E402

# Parts of the firmware sources the Makefiles never use (docs, IDE projects, DSP/RTOS libraries, examples).
# The release smoke test builds from the pruned copies, so a wrong entry fails the release.
PRUNE = {
    "foc": ["docs", "MDK-ARM", "Arduino", ".github", "Drivers/CMSIS/Lib", "Drivers/CMSIS/DSP_Lib", "Drivers/CMSIS/RTOS",
            "Drivers/CMSIS/Device/ST/STM32F1xx/Source"],
    "gen2": ["Arduino Examples", "PlatformIO Examples", "ai_guidelines*.md", "prompt.md",
             "HoverBoardGigaDevice/tool-openocd", "HoverBoardGigaDevice/RTE", "HoverBoardGigaDevice/Device",
             "HoverBoardGigaDevice/BinariesToFlash", "HoverBoardGigaDevice/Listings", "HoverBoardGigaDevice/*.uvprojx",
             "HoverBoardGigaDevice/*.tsc", "HoverBoardGigaDevice/*.tsp", "HoverBoardGigaDevice/*.bat"],
}
PREBUILT_EXTRA = {"foc": ["bench"], "gen2": ["gen2-slave", "gen2-idle"]}     # besides the menu profiles


def run(*cmd, **kw):
    print("$", " ".join(map(str, cmd)), flush=True)
    subprocess.run(list(map(str, cmd)), check=True, **kw)


def prebuilt(out: Path) -> list[str]:
    """Firmware for every board x profile with default settings (what `build PROFILE --board B` gives)."""
    build.FIRMWARE_DIR = out
    made = []
    for b in boards.all_boards():
        for prof in handle_profiles(b.firmware) + PREBUILT_EXTRA.get(b.firmware, []):
            build.build(prof, b.name)
            made.append(f"{prof}_{b.name}")
    return made


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", required=True)
    ap.add_argument("--no-tools-install", action="store_true", help="use the compiler/openocd already in tools/ or PATH")
    a = ap.parse_args()

    plat = tools.plat()
    name = f"hoverflash-{a.version}-{plat}"
    dist = REPO / "dist"
    work = REPO / "build" / "release"
    shutil.rmtree(work, ignore_errors=True)
    shutil.rmtree(dist / name, ignore_errors=True)
    work.mkdir(parents=True)

    if not a.no_tools_install:
        run(sys.executable, REPO / "hoverflash.py", "tools", "install")
    if not (tools.installed("openocd")):
        raise SystemExit("xPack openocd is not in tools/: it goes into the release (hoverflash tools install openocd)")

    # 1. executable
    run(sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--console", "--name", "hoverflash",
        "--add-data", f"{REPO / 'hf' / 'locales'}{os.pathsep}hf/locales",
        "--distpath", work / "pyi-dist", "--workpath", work / "pyi-work", "--specpath", work, REPO / "hoverflash.py")
    out = dist / name
    shutil.copytree(work / "pyi-dist" / "hoverflash", out)

    # 2. data next to the executable (ROOT of a frozen hoverflash is its folder)
    ign = shutil.ignore_patterns(".git", "build", "build*", ".pio", "__pycache__")
    shutil.copytree(REPO / "boards", out / "boards", ignore=ign)
    for sub in ("foc", "gen2"):
        shutil.copytree(REPO / sub, out / sub, ignore=ign)
        commit = subprocess.run(["git", "-C", str(REPO / sub), "rev-parse", "--short", "HEAD"],
                                capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip()
        (out / sub / ".hoverflash-commit").write_text(commit + "\n", encoding="utf-8")
        for pattern in PRUNE[sub]:
            for p in (out / sub).glob(pattern):
                shutil.rmtree(p) if p.is_dir() else p.unlink()
    shutil.copytree(tools.installed("openocd"), out / "tools" / tools.installed("openocd").name)
    for f in ("README.md", "README.ru.md", "LICENSE"):
        shutil.copy2(REPO / f, out / f)
    (out / "VERSION").write_text(f"{a.version} {plat}\n", encoding="utf-8")

    # 3. prebuilt firmware
    made = prebuilt(out / "firmware")
    print(f"prebuilt firmware: {len(made)}")

    # 4. smoke test of the executable in its folder
    exe = out / ("hoverflash.exe" if sys.platform == "win32" else "hoverflash")
    run(exe, "profiles")
    run(exe, "board", "list")
    run(exe, "--lang", "ru", "tools", "list")
    smoke_env = dict(tools.env())          # the compiler of this machine (tools/ of the repo or PATH)
    for prof, board in (("hovercar", "stm32"), ("gen2-master", "tt-sd22")):
        run(exe, "build", prof, "--board", board, "--tag", "smoke", env=smoke_env)
    for p in (out / "firmware").glob("*_smoke.*"):
        p.unlink()
    shutil.rmtree(out / "logs", ignore_errors=True)

    # 5. archive
    if sys.platform == "win32":
        arc = dist / f"{name}.zip"
        with zipfile.ZipFile(arc, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(out.rglob("*")):
                z.write(p, Path(name) / p.relative_to(out))
    else:
        arc = dist / f"{name}.tar.gz"
        with tarfile.open(arc, "w:gz") as t:
            t.add(out, arcname=name)
    print(f"{arc} ({arc.stat().st_size >> 20} MB)")
    if gh := os.environ.get("GITHUB_OUTPUT"):
        with open(gh, "a", encoding="utf-8") as f:
            f.write(f"archive={arc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
