"""hoverflash: flashing and diagnostics tools for hoverboard mainboards."""

import sys
from pathlib import Path

# Source checkout: the repository. Release (PyInstaller): the folder of the executable — boards/, foc/, gen2/,
# firmware/, tools/ and the user's logs/backups/setups live next to it (a portable folder).
ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"
BACKUP_DIR = ROOT / "backups"
FIRMWARE_DIR = ROOT / "firmware"
