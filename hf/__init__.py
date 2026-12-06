"""hoverflash: инструменты прошивки и диагностики плат гироскутеров."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"
BACKUP_DIR = ROOT / "backups"
FIRMWARE_DIR = ROOT / "firmware"
