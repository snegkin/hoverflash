"""User settings: ~/.config/hoverflash/config.toml (or $HOVERFLASH_CONFIG).

    lang = "en"            # interface language: en | ru
    foc_dir = "~/src/foc"  # FOC sources (default: the foc/ submodule)
    wait = 60              # seconds to wait for the board to power on

Environment overrides: HOVERFLASH_LANG, HOVERFLASH_FOC_DIR. Command line options override everything.
"""

import os
import tomllib
from pathlib import Path

KEYS = {"lang": str, "foc_dir": str, "wait": float}


def path() -> Path:
    env = os.environ.get("HOVERFLASH_CONFIG")
    if env:
        return Path(env).expanduser()
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "hoverflash" / "config.toml"


def load() -> dict:
    p = path()
    cfg: dict = {}
    if p.exists():
        try:
            data = tomllib.loads(p.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as e:
            raise SystemExit(f"{p}: {e}")
        for k, t in KEYS.items():
            if k in data:
                cfg[k] = t(data[k])
    if os.environ.get("HOVERFLASH_LANG"):
        cfg["lang"] = os.environ["HOVERFLASH_LANG"]
    if os.environ.get("HOVERFLASH_FOC_DIR"):
        cfg["foc_dir"] = os.environ["HOVERFLASH_FOC_DIR"]
    return cfg


def save(key: str, value: str) -> Path:
    """Set one key, keeping the others (the file is small and written by this tool)."""
    if key not in KEYS:
        raise SystemExit(f"unknown setting {key}; known: {', '.join(KEYS)}")
    KEYS[key](value)            # type check
    p = path()
    data = tomllib.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    data[key] = KEYS[key](value)
    p.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for k, v in data.items():
        lines.append(f'{k} = "{v}"' if isinstance(v, str) else f"{k} = {v}")
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p
