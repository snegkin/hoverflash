#!/usr/bin/env python3
"""hoverflash — прошивка и диагностика плат гироскутеров (STM32F103 / GD32F103 / AT32F403)
через ST-Link + OpenOCD.

Команды:
  probe            определить МК, защиту, размер флеш-памяти, UID
  backup           сохранить флеш-память (два чтения со сверкой)
  unlock           снять защиту от чтения (СТИРАЕТ ПРОШИВКУ, только STM32/GD32)
  flash FILE.bin   записать прошивку (перед этим резервная копия, после — сверка)
  verify FILE.bin  сравнить флеш-память с файлом

Каждый запуск пишет журнал в logs/ (включая полный вывод openocd).
При ошибках выводятся вероятные причины и что делать.
"""

import argparse
import sys
from pathlib import Path

from hf import BACKUP_DIR, chip as chipmod, log, ocd


def existing_file(s: str) -> Path:
    p = Path(s).expanduser().resolve()
    if not p.is_file():
        raise argparse.ArgumentTypeError(f"файл не найден: {p}")
    return p


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wait", type=float, default=60, metavar="SEC",
                    help="сколько секунд ждать включения платы (по умолчанию 60)")
    ap.add_argument("--backup-dir", type=Path, default=BACKUP_DIR, help="папка резервных копий")
    ap.add_argument("-v", "--verbose", action="store_true", help="показывать вывод openocd")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("probe", help="определить МК и состояние защиты")
    b = sub.add_parser("backup", help="сохранить флеш-память")
    b.add_argument("-o", "--output", type=Path)
    u = sub.add_parser("unlock", help="снять защиту (стирает флеш)")
    u.add_argument("-y", "--yes", action="store_true", help="не спрашивать подтверждение")
    f = sub.add_parser("flash", help="записать прошивку")
    f.add_argument("file", type=existing_file)
    f.add_argument("-y", "--yes", action="store_true", help="не спрашивать подтверждение")
    f.add_argument("--no-backup", action="store_true", help="не делать резервную копию перед записью")
    v = sub.add_parser("verify", help="сравнить флеш с файлом")
    v.add_argument("file", type=existing_file)
    return ap


def main() -> int:
    args = build_parser().parse_args()
    log.setup(args.cmd, args.verbose)
    try:
        chip = chipmod.probe_wait(args.wait)
        log.info(chip.describe() + "\n")
        if args.cmd == "backup":
            chipmod.backup(chip, args.output, args.backup_dir)
        elif args.cmd == "unlock":
            chipmod.unlock(chip, assume_yes=args.yes)
        elif args.cmd == "flash":
            chipmod.flash(chip, args.file, assume_yes=args.yes, make_backup=not args.no_backup,
                          backup_dir=args.backup_dir)
        elif args.cmd == "verify":
            if not chipmod.verify(args.file):
                return 1
        return 0
    except ocd.OpenOCDError as e:
        ocd.report(e)
        return 2
    except SystemExit as e:
        if isinstance(e.code, str):
            log.error(e.code)
            return 1
        raise
    except KeyboardInterrupt:
        log.error("прервано пользователем")
        return 130


if __name__ == "__main__":
    sys.exit(main())
