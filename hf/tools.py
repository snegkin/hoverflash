"""External programs: openocd, the ARM compiler, make.

They are looked up first in tools/ next to hoverflash (installed by `hoverflash tools install` from the
xPack portable builds, pinned versions with sha256), then in PATH. Builds run with tools/*/bin first in PATH,
so the Makefiles find arm-none-eabi-gcc (and on Windows make's sh/cp/sed from xPack windows-build-tools).
"""

import hashlib
import os
import platform
import shutil
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from . import ROOT, log
from .i18n import _

TOOLS_DIR = ROOT / "tools"

# xPack portable builds: https://github.com/xpack-dev-tools — version and sha256 per platform, pinned.
# gcc 14.2.1 is the compiler the boards were verified with.
PACKAGES = {
    "gcc": {
        "repo": "arm-none-eabi-gcc-xpack", "name": "arm-none-eabi-gcc", "version": "14.2.1-1.1",
        "provides": ["arm-none-eabi-gcc"],
        # 1 GB unpacked; the firmware needs C for Cortex-M3 (thumb/v7-m: STM32/GD32/AT32/GD32F130) and
        # Cortex-M23 (thumb/v8-m.base: GD32E230 in Gen2.x). Without the rest: ~180 MB, byte-identical builds.
        "multilib": {"dirs": ["arm-none-eabi/lib/thumb", "lib/gcc/arm-none-eabi/*/thumb"], "keep": ["v7-m", "v8-m.base"]},
        "prune": ["arm-none-eabi/lib/arm", "lib/gcc/arm-none-eabi/*/arm", "bin/*gdb*", "bin/*gfortran*",
                  "bin/*lto-dump*", "bin/*ld.gold*", "arm-none-eabi/bin/ld.gold*", "lib/python3*", "share",
                  "libexec/gcc/arm-none-eabi/*/f951*", "libexec/gcc/arm-none-eabi/*/lto1*",
                  "libexec/gcc/arm-none-eabi/*/cc1plus*"],
        "sha256": {
            "linux-x64": "ed8c7d207a85d00da22b90cf80ab3b0b2c7600509afadf6b7149644e9d4790a6",
            "linux-arm64": "a1ac95c8d9347020d61e387e644a2c1806556b77162958a494d2f5f3d5fe7053",
            "darwin-x64": "b5bf8d5af099fd464d1543e5b8901308fb64116fa7a244426cacf4ff1b882fc7",
            "darwin-arm64": "f52ea3760c53b25d726a7345be60a210736293db85f92daa39d1d22d34e2c995",
            "win32-x64": "0b2d496b383ba578182eb57b3f7d35ff510e36eda56257883b902fa07c3bba55",
        },
    },
    "openocd": {
        "repo": "openocd-xpack", "name": "openocd", "version": "0.12.0-7",
        "provides": ["openocd"],
        "sha256": {
            "linux-x64": "94b3790983beaf8ed57e646c0620dd66d705fddae03d290823a6ed3b439468d6",
            "linux-arm64": "db73a3ab91c556ecec2405a7e02d404b11139df6aba1031cad94a7e6766d06cc",
            "darwin-x64": "668ad25350103a4357e11629ec833eae5982e973889ce25bad0c2963e37fa8bf",
            "darwin-arm64": "667342c086984f3e5a55b4e0d5f711add13fb04de040fca493303000e6c19327",
            "win32-x64": "6bfd3c97135aafef8affc9af1acf34fd0e2b9ca26044506f6abd7f95b7630052",
        },
    },
    "make": {      # Windows only: make + busybox (sh, cp, sed, ...) for the firmware Makefiles
        "repo": "windows-build-tools-xpack", "name": "windows-build-tools", "version": "4.4.1-3",
        "provides": ["make"],
        "sha256": {"win32-x64": "113d4dfdbbc56dc9b865c9f75d38cd0da82f0d7094187e6f7a803fe6eef1d218"},
    },
}


class ToolsError(Exception):
    pass


def plat() -> str:
    osname = {"linux": "linux", "win32": "win32", "darwin": "darwin"}.get(sys.platform, sys.platform)
    m = platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(m, m)
    return f"{osname}-{arch}"


def _exe(name: str) -> str:
    return name + ".exe" if sys.platform == "win32" else name


def bin_dirs() -> list[Path]:
    return sorted(p for p in TOOLS_DIR.glob("xpack-*/bin") if p.is_dir()) if TOOLS_DIR.exists() else []


def which(name: str) -> str | None:
    """tools/ first, then PATH."""
    for d in bin_dirs():
        p = d / _exe(name)
        if p.exists():
            return str(p)
    return shutil.which(name)


def env() -> dict:
    """Environment for builds: tools/*/bin first in PATH."""
    e = dict(os.environ)
    dirs = [str(d) for d in bin_dirs()]
    if dirs:
        e["PATH"] = os.pathsep.join(dirs + [e.get("PATH", "")])
    return e


def needed() -> list[str]:
    """Packages that make sense on this platform (make comes from the system on Linux/macOS)."""
    return [k for k, p in PACKAGES.items() if plat() in p["sha256"]]


def hint(tool: str) -> str:
    """How to get a missing program on this platform."""
    pkg = {"arm-none-eabi-gcc": "gcc", "openocd": "openocd", "make": "make"}.get(tool)
    if pkg and pkg in needed():
        return _("not found: hoverflash tools install {pkg}").format(pkg=pkg)
    if sys.platform == "linux":
        apt = {"make": "make", "git": "git"}.get(tool, tool)
        return _("not found (sudo apt install {pkg})").format(pkg=apt)
    if sys.platform == "darwin" and tool in ("make", "git"):
        return _("not found (xcode-select --install)")
    return _("not found")


def installed(key: str) -> Path | None:
    p = PACKAGES[key]
    d = TOOLS_DIR / f"xpack-{p['name']}-{p['version']}"
    return d if d.is_dir() else None


def _asset(key: str) -> tuple[str, str, str]:
    p = PACKAGES[key]
    pl = plat()
    if pl not in p["sha256"]:
        raise ToolsError(_("{pkg}: no build for {plat}").format(pkg=key, plat=pl))
    ext = "zip" if pl.startswith("win32") else "tar.gz"
    name = f"xpack-{p['name']}-{p['version']}-{pl}.{ext}"
    url = f"https://github.com/xpack-dev-tools/{p['repo']}/releases/download/v{p['version']}/{name}"
    return name, url, p["sha256"][pl]


def _safe_extract(archive: Path, dest: Path) -> None:
    dest = dest.resolve()

    def check(name: str) -> None:
        target = (dest / name).resolve()
        if target != dest and dest not in target.parents:
            raise ToolsError(_("unsafe path in the archive: {name}").format(name=name))

    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for n in z.namelist():
                check(n)
            z.extractall(dest)
    else:
        with tarfile.open(archive) as t:
            for m in t.getmembers():
                check(m.name)
                if m.islnk() or m.issym():
                    check(os.path.join(os.path.dirname(m.name), m.linkname))
            t.extractall(dest)


def _prune(top: Path, pkg: dict) -> None:
    """Remove what the firmware builds never use (other CPU libraries, gdb, Fortran, LTO)."""
    ml = pkg.get("multilib")
    if ml:
        for pattern in ml["dirs"]:
            for d in top.glob(pattern):
                for sub in d.iterdir():
                    if sub.name not in ml["keep"]:
                        shutil.rmtree(sub) if sub.is_dir() else sub.unlink()
    for pattern in pkg.get("prune", []):
        for p in top.glob(pattern):
            shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()


def install(keys: list[str], force: bool = False, opener=urllib.request.urlopen) -> None:
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    for key in keys:
        if key not in PACKAGES:
            raise ToolsError(_("unknown package {pkg}; known: {known}").format(pkg=key, known=", ".join(PACKAGES)))
        if installed(key) and not force:
            log.info(_("{pkg}: already installed ({path})").format(pkg=key, path=installed(key)))
            continue
        name, url, sha = _asset(key)
        log.info(_("{pkg}: downloading {url}").format(pkg=key, url=url))
        with tempfile.TemporaryDirectory(dir=TOOLS_DIR) as td:
            arc = Path(td) / name
            h = hashlib.sha256()
            with opener(url) as r, open(arc, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                done, last = 0, -1
                while chunk := r.read(1 << 20):
                    f.write(chunk)
                    h.update(chunk)
                    done += len(chunk)
                    if total and done * 10 // total != last:
                        last = done * 10 // total
                        log.info(f"  {done >> 20} / {total >> 20} MB")
            if h.hexdigest() != sha:
                raise ToolsError(_("{pkg}: checksum mismatch, the download is damaged or replaced — not installed").format(pkg=key))
            tmp = Path(td) / "x"
            _safe_extract(arc, tmp)
            tops = list(tmp.iterdir())
            if len(tops) != 1 or not (tops[0] / "bin").is_dir():
                raise ToolsError(_("{pkg}: unexpected archive layout").format(pkg=key))
            p = PACKAGES[key]
            _prune(tops[0], p)
            for old in TOOLS_DIR.glob(f"xpack-{p['name']}-*"):         # other versions of the same package
                shutil.rmtree(old)
            tops[0].rename(TOOLS_DIR / tops[0].name)
        log.info(_("{pkg}: installed in {path}").format(pkg=key, path=installed(key)))


def status() -> list[tuple[str, str, str | None]]:
    """(package, pinned version, found path) for this platform."""
    return [(k, PACKAGES[k]["version"], which(PACKAGES[k]["provides"][0])) for k in needed()]
