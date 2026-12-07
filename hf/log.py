"""Session log: everything the user sees plus full openocd output goes to a file in logs/."""

import logging
import sys
import time
from pathlib import Path

from . import LOG_DIR
from .i18n import _

_log = logging.getLogger("hoverflash")
_logfile: Path | None = None


def setup(command: str, verbose: bool = False) -> Path:
    global _logfile
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    _logfile = LOG_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}_{command}.log"
    _log.setLevel(logging.DEBUG)
    fh = logging.FileHandler(_logfile, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-5s %(message)s"))
    fh.setLevel(logging.DEBUG)
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(logging.Formatter("%(message)s"))
    ch.setLevel(logging.DEBUG if verbose else logging.INFO)
    _log.addHandler(fh)
    _log.addHandler(ch)
    _log.debug("argv: %s", " ".join(sys.argv))
    return _logfile


def logfile() -> Path | None:
    return _logfile


def info(msg: str) -> None:
    _log.info(msg)


def warn(msg: str) -> None:
    _log.warning(_("WARNING: ") + msg)


def error(msg: str) -> None:
    _log.error(_("ERROR: ") + msg)


def debug(msg: str) -> None:
    _log.debug(msg)
