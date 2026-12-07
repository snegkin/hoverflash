#!/usr/bin/env python3
"""hoverflash — прошивка и диагностика плат гироскутеров (STM32F103 / GD32F103 / AT32F403)
через ST-Link + OpenOCD.

Команды:
  probe            определить МК, защиту, размер флеш-памяти, UID
  identify         определить разводку платы (BOARD_VARIANT) по настройке выводов работающей
                   прошивки — только чтение, работает и с заводской защищённой прошивкой
  backup           сохранить флеш-память (два чтения со сверкой)
  unlock           снять защиту от чтения (СТИРАЕТ ПРОШИВКУ, только STM32/GD32)
  flash FILE.bin   записать прошивку (перед этим резервная копия, после — сверка)
  verify FILE.bin  сравнить флеш-память с файлом
  profiles         список профилей сборки (варианты ручек) и плат
  build PROFILE    собрать прошивку FOC: --board stm32|gd32|gd32b|at32|alt1, --cells, --imax, --nmax, --mode,
                   --set ИМЯ=ЗНАЧ, --unset ИМЯ  (результат в firmware/)
  doctor           проверить окружение: openocd, компилятор, ST-Link и версию его прошивки
  test             автотест работающей прошивки FOC (цикл, прерывания, питание, батарея,
                   датчики тока и Холла, ручки) с разбором ошибок
  monitor          показывать состояние прошивки FOC на лету (--time, --interval)
  spin             СТЕНД (прошивка профиля bench): импульс газа <=1 с на малых оборотах,
                   --throttle N (<=100), --perm L R (порядок Холлов 0-5), --swap; --search — перебор
  board list|show|new|set|header [ИМЯ] [ключ=значение ...]
                   описания плат boards/<имя>.toml: выводы, Холлы, особенности, батарея, направление;
                   new ИМЯ --from at32 — новая плата на основе известной
  calibrate-battery --volts V   записать калибровку батареи (АЦП у работающей FOC при напряжении V)
  explain [LOG]    разобрать журнал из logs/ (по умолчанию — последний с ошибкой)

Каждый запуск пишет журнал в logs/ (включая полный вывод openocd).
При ошибках выводятся вероятные причины и что делать.
"""

import argparse
import sys
from pathlib import Path

from hf import BACKUP_DIR, bench, boardcmd, build as buildmod, chip as chipmod, diag, identify, log, ocd
from hf.profiles import PROFILES
from hf import boards as boardsmod


def existing_file(s: str) -> Path:
    p = Path(s).expanduser().resolve()
    if not p.is_file():
        raise argparse.ArgumentTypeError(f"файл не найден: {p}")
    return p


def explain_log(path: Path | None) -> int:
    from hf import LOG_DIR
    from hf.errors import explain
    if path is None:
        cands = [p for p in sorted(LOG_DIR.glob("*.log"), reverse=True)
                 if "_explain" not in p.name and " ERROR " in p.read_text(errors="replace")]
        if not cands:
            log.info("В logs/ нет журналов с ошибками.")
            return 0
        path = cands[0]
    text = path.read_text(errors="replace")
    log.info(f"Журнал: {path}")
    for line in text.splitlines():
        if " ERROR " in line:
            log.info("  " + line.split(" ERROR ", 1)[1].strip())
    hints = explain(text)
    if not hints:
        log.info("Известных проблем в журнале не найдено.")
    for what, fix in hints:
        log.info(f"  • {what}\n    → {fix}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wait", type=float, default=60, metavar="SEC",
                    help="сколько секунд ждать включения платы (по умолчанию 60)")
    ap.add_argument("--backup-dir", type=Path, default=BACKUP_DIR, help="папка резервных копий")
    ap.add_argument("-v", "--verbose", action="store_true", help="показывать вывод openocd")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("probe", help="определить МК и состояние защиты")
    sub.add_parser("identify", help="определить разводку платы по работающей прошивке")
    b = sub.add_parser("backup", help="сохранить флеш-память")
    b.add_argument("-o", "--output", type=Path)
    u = sub.add_parser("unlock", help="снять защиту (стирает флеш)")
    u.add_argument("-y", "--yes", action="store_true", help="не спрашивать подтверждение")
    u.add_argument("--flash", type=existing_file, metavar="ФАЙЛ",
                   help="после снятия защиты дождаться перезапуска питания и сразу записать прошивку")
    f = sub.add_parser("flash", help="записать прошивку")
    f.add_argument("file", type=existing_file)
    f.add_argument("-y", "--yes", action="store_true", help="не спрашивать подтверждение")
    f.add_argument("--no-backup", action="store_true", help="не делать резервную копию перед записью")
    v = sub.add_parser("verify", help="сравнить флеш с файлом")
    v.add_argument("file", type=existing_file)
    sub.add_parser("profiles", help="список профилей сборки и плат")
    bd = sub.add_parser("build", help="собрать прошивку FOC по профилю")
    bd.add_argument("profile", choices=list(PROFILES))
    bd.add_argument("--board", required=True, help="плата: имя файла boards/<имя>.toml")
    bd.add_argument("--legacy-variant", action="store_true",
                    help="собрать по BOARD_VARIANT вместо файла платы (для сверки)")
    bd.add_argument("--foc-dir", type=Path, default=buildmod.DEFAULT_FOC_DIR)
    bd.add_argument("--cells", type=int, help="число банок батареи (10 = 36 В, 12 = 43 В)")
    bd.add_argument("--imax", type=int, help="макс. ток мотора, А")
    bd.add_argument("--nmax", type=int, help="макс. обороты, об/мин")
    bd.add_argument("--mode", choices=["vlt", "trq", "spd"], help="режим: напряжение/момент/скорость")
    bd.add_argument("--set", action="append", default=[], metavar="ИМЯ=ЗНАЧ", help="произвольный #define")
    bd.add_argument("--unset", action="append", default=[], metavar="ИМЯ", help="выключить #define")
    bd.add_argument("--tag", help="суффикс имени файла")
    sp = sub.add_parser("spin", help="стенд: короткий импульс газа (прошивка профиля bench)")
    sp.add_argument("--throttle", type=int, default=50, help="газ из 1000, не больше 100 (по умолчанию 50)")
    sp.add_argument("--time", type=float, default=1.0, help="длительность импульса, не больше 1 с")
    sp.add_argument("--perm", type=int, nargs=2, default=[0, 0], metavar=("L", "R"),
                    help="порядок Холлов левого/правого: 0..5 = UVW UWV VUW VWU WUV WVU")
    sp.add_argument("--swap", action="store_true", help="переставить разъёмы Холлов между моторами (с --search: перебирать только этот случай)")
    sp.add_argument("--search", action="store_true", help="перебрать все порядки и привязки (12 импульсов)")
    sp.add_argument("--motor", choices=["L", "R"], required=True, help="какой мотор крутить: L или R")
    sp.add_argument("--save", action="store_true",
                    help="с --search: записать найденный порядок Холлов в файл платы")
    sp.add_argument("--rpm-max", type=int, default=60, help="автостоп выше этих оборотов (по умолчанию 60)")
    bo = sub.add_parser("board", help="описания плат (boards/*.toml)")
    bo.add_argument("action", choices=["list", "show", "new", "set", "header"])
    bo.add_argument("name", nargs="?")
    bo.add_argument("kv", nargs="*", metavar="ключ=значение")
    bo.add_argument("--from", dest="base", help="для new: исходная плата (по умолчанию stm32)")
    cb = sub.add_parser("calibrate-battery", help="калибровка напряжения батареи в файл платы")
    cb.add_argument("--volts", type=float, required=True, help="реальное напряжение сейчас (по ЛБП/мультиметру), В")
    sub.add_parser("doctor", help="проверить окружение и ST-Link")
    ex = sub.add_parser("explain", help="разобрать журнал")
    ex.add_argument("logfile", nargs="?", type=existing_file)
    t = sub.add_parser("test", help="автотест работающей прошивки FOC")
    t.add_argument("--elf", type=existing_file, help="ELF прошивки (по умолчанию — последняя прошитая в эту плату)")
    m = sub.add_parser("monitor", help="состояние прошивки FOC на лету")
    m.add_argument("--elf", type=existing_file)
    m.add_argument("--time", type=float, default=3600, help="длительность, с")
    m.add_argument("--interval", type=float, default=0.3, help="пауза между опросами, с")
    return ap


def main() -> int:
    args = build_parser().parse_args()
    log.setup(args.cmd, args.verbose)
    if args.cmd == "profiles":
        log.info(buildmod.list_profiles())
        return 0
    if args.cmd == "build":
        extra = buildmod.parse_quick(args)
        for kv in args.set:
            if "=" not in kv:
                log.error(f"--set ожидает ИМЯ=ЗНАЧ, получено {kv!r}")
                return 1
            k, v = kv.split("=", 1)
            extra[k.strip()] = v.strip()
        try:
            buildmod.build(args.profile, args.board, foc_dir=args.foc_dir.expanduser(), extra_set=extra,
                           extra_unset=args.unset, tag=args.tag, legacy_variant=args.legacy_variant)
            return 0
        except buildmod.BuildError as e:
            log.error(str(e))
            return 1
    if args.cmd == "doctor":
        return diag.doctor()
    if args.cmd == "board":
        try:
            return boardcmd.cmd_board(args.action, args.name, args.kv, args.base)
        except boardsmod.BoardError as e:
            log.error(str(e))
            return 1
    if args.cmd == "explain":
        return explain_log(args.logfile)
    try:
        chip = chipmod.probe_wait(args.wait)
        log.info(chip.describe() + "\n")
        if args.cmd == "identify":
            return identify.identify(chip)
        if args.cmd == "backup":
            chipmod.backup(chip, args.output, args.backup_dir)
        elif args.cmd == "unlock":
            chipmod.unlock(chip, assume_yes=args.yes)
            if args.flash:
                chip = chipmod.wait_power_cycle()
                log.info(chip.describe() + "\n")
                if chip.rdp:
                    log.error("защита всё ещё включена после перезапуска питания")
                    return 1
                chipmod.flash(chip, args.flash, assume_yes=True, make_backup=False, backup_dir=args.backup_dir)
                diag.record_flash(chip, args.flash)
        elif args.cmd == "flash":
            chipmod.flash(chip, args.file, assume_yes=args.yes, make_backup=not args.no_backup,
                          backup_dir=args.backup_dir)
            diag.record_flash(chip, args.file)
        elif args.cmd == "verify":
            if not chipmod.verify(args.file):
                return 1
            if args.file.with_suffix(".elf").exists():
                diag.record_flash(chip, args.file)     # совпало — запомнить, что прошито в эту плату
                log.info("Записано в журнал прошитых плат (test/monitor найдут ELF).")
        elif args.cmd == "test":
            return diag.print_tests(diag.run_tests(chip, args.elf))
        elif args.cmd == "spin":
            if args.search:
                return bench.search(chip, args.throttle, args.time, args.motor,
                                    swaps=(1,) if args.swap else (0, 1), rpm_max=args.rpm_max, save=args.save)
            return bench.spin(chip, args.throttle, args.time, tuple(args.perm), int(args.swap), args.motor,
                              rpm_max=args.rpm_max)
        elif args.cmd == "calibrate-battery":
            return boardcmd.calibrate_battery(chip, args.volts)
        elif args.cmd == "monitor":
            diag.monitor(chip, args.elf, args.time, args.interval)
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
