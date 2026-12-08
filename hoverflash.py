#!/usr/bin/env python3
"""hoverflash — flashing and diagnostics of hoverboard mainboards (STM32F103 / GD32F103 / AT32F403)
via ST-Link + OpenOCD."""

import argparse
import sys
from pathlib import Path

from hf import BACKUP_DIR, config, i18n
from hf.i18n import N_, _

DESCRIPTION = N_("""\
hoverflash — flashing and diagnostics of hoverboard mainboards (STM32F103 / GD32F103 / AT32F403)
via ST-Link + OpenOCD.

Commands:
  probe            detect the MCU, read protection, flash size, UID
  identify         detect the board pinout from the pin setup of the running firmware —
                   read-only, works with protected stock firmware too
  backup           save the flash (read twice and compared)
  unlock           remove read protection (ERASES THE FIRMWARE, STM32/GD32 only)
  flash FILE.bin   write firmware (backup before, verify after)
  verify FILE.bin  compare the flash with a file
  profiles         list build profiles (handle setups) and boards
  setup [NAME]     menu: choose how the handles, brake, reverse and limits behave for a board
                   (only what its firmware offers); saved as setups/NAME.toml
  build PROFILE    build firmware (FOC or Gen2.x): --board NAME, --cells, --imax, --nmax, --mode,
                   --set NAME=VALUE, --unset NAME  (output in firmware/); or build --setup NAME
  doctor           check the environment: openocd, compiler, ST-Link and its firmware version
  tools install    download the compiler (and openocd, make on Windows) into tools/ — pinned
                   xPack builds, checked by sha256; tools list — what is found where
  test             self-test of running FOC firmware (loop, interrupts, power, battery,
                   current and hall sensors, handles) with error analysis
  monitor          live FOC firmware state (--time, --interval)
  spin             BENCH (bench profile firmware): throttle pulse <=1 s at low speed,
                   --throttle N (<=100), --perm L R (hall order 0-5), --swap; --search tries all
  board list|show|new|set|header [NAME] [key=value ...]
                   board descriptions boards/<name>.toml: pins, halls, quirks, battery, direction;
                   new NAME --from at32 — a new board based on a known one
  calibrate-battery --volts V   store the battery calibration (ADC of running FOC at voltage V)
  config [KEY VALUE]            show or change settings (lang, foc_dir, wait)
  explain [LOG]    analyse a log from logs/ (default: the latest one with an error)

Every run writes a log to logs/ (including the full openocd output).
On errors the likely causes and what to do are printed.
Settings: {config}
""")


def existing_file(s: str) -> Path:
    p = Path(s).expanduser().resolve()
    if not p.is_file():
        raise argparse.ArgumentTypeError(_("file not found: {path}").format(path=p))
    return p


def explain_log(path: Path | None) -> int:
    from hf import LOG_DIR, log
    from hf.errors import explain
    if path is None:
        cands = [p for p in sorted(LOG_DIR.glob("*.log"), reverse=True)
                 if "_explain" not in p.name and " ERROR " in p.read_text(errors="replace")]
        if not cands:
            log.info(_("No logs with errors in logs/."))
            return 0
        path = cands[0]
    text = path.read_text(errors="replace")
    log.info(_("Log: {path}").format(path=path))
    for line in text.splitlines():
        if " ERROR " in line:
            log.info("  " + line.split(" ERROR ", 1)[1].strip())
    hints = explain(text)
    if not hints:
        log.info(_("No known problems found in the log."))
    for what, fix in hints:
        log.info(f"  • {what}\n    → {fix}")
    return 0


def build_parser(cfg: dict) -> argparse.ArgumentParser:
    from hf import build as buildmod
    from hf.profiles import PROFILES
    ap = argparse.ArgumentParser(description=_(DESCRIPTION).format(config=config.path()),
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lang", choices=i18n.LANGS, help=_("interface language (default: from settings, else en)"))
    ap.add_argument("--wait", type=float, default=cfg.get("wait", 60), metavar="SEC",
                    help=_("seconds to wait for the board to power on (default 60)"))
    ap.add_argument("--backup-dir", type=Path, default=BACKUP_DIR, help=_("backup folder"))
    ap.add_argument("-v", "--verbose", action="store_true", help=_("show openocd output"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("probe", help=_("detect the MCU and read protection"))
    sub.add_parser("identify", help=_("detect the board pinout from the running firmware"))
    b = sub.add_parser("backup", help=_("save the flash"))
    b.add_argument("-o", "--output", type=Path)
    u = sub.add_parser("unlock", help=_("remove read protection (erases the flash)"))
    u.add_argument("-y", "--yes", action="store_true", help=_("do not ask for confirmation"))
    u.add_argument("--flash", type=existing_file, metavar=_("FILE"),
                   help=_("after unlocking wait for a power cycle and write this firmware right away"))
    f = sub.add_parser("flash", help=_("write firmware"))
    f.add_argument("file", type=existing_file)
    f.add_argument("-y", "--yes", action="store_true", help=_("do not ask for confirmation"))
    f.add_argument("--no-backup", action="store_true", help=_("no backup before writing"))
    v = sub.add_parser("verify", help=_("compare the flash with a file"))
    v.add_argument("file", type=existing_file)
    sub.add_parser("profiles", help=_("list build profiles and boards"))
    bd = sub.add_parser("build", help=_("build firmware for a profile (FOC or Gen2.x, by the board)"))
    bd.add_argument("profile", nargs="?", choices=list(PROFILES))
    bd.add_argument("--board", help=_("board: name of boards/<name>.toml"))
    bd.add_argument("--setup", help=_("build a setup made with the setup menu (setups/<name>.toml)"))
    bd.add_argument("--legacy-variant", action="store_true",
                    help=_("build with BOARD_VARIANT instead of the board file (for comparison)"))
    bd.add_argument("--foc-dir", type=Path,
                    default=Path(cfg["foc_dir"]) if "foc_dir" in cfg else buildmod.DEFAULT_FOC_DIR,
                    help=_("FOC sources (default: the foc/ submodule)"))
    bd.add_argument("--gen2-dir", type=Path,
                    default=Path(cfg["gen2_dir"]) if "gen2_dir" in cfg else buildmod.DEFAULT_GEN2_DIR,
                    help=_("Gen2.x sources for split boards (default: the gen2/ submodule)"))
    bd.add_argument("--cells", type=int, help=_("battery cells (10 = 36 V, 12 = 43 V)"))
    bd.add_argument("--imax", type=int, help=_("max motor current, A"))
    bd.add_argument("--nmax", type=int, help=_("max speed, rpm"))
    bd.add_argument("--mode", choices=["vlt", "trq", "spd"], help=_("control mode: voltage/torque/speed"))
    bd.add_argument("--set", action="append", default=[], metavar=_("NAME=VALUE"), help=_("any #define"))
    bd.add_argument("--unset", action="append", default=[], metavar=_("NAME"), help=_("disable a #define"))
    bd.add_argument("--tag", help=_("file name suffix"))
    su = sub.add_parser("setup", help=_("menu: how the handles, brake, reverse, limits behave; saved for build --setup"))
    su.add_argument("name", nargs="?", help=_("setup name (setups/<name>.toml); new if it does not exist"))
    su.add_argument("--show", action="store_true", help=_("print the setup and the config.h edits, no menu"))
    sp = sub.add_parser("spin", help=_("bench: short throttle pulse (bench profile firmware)"))
    sp.add_argument("--throttle", type=int, default=50, help=_("throttle out of 1000, at most 100 (default 50)"))
    sp.add_argument("--time", type=float, default=1.0, help=_("pulse length, at most 1 s"))
    sp.add_argument("--perm", type=int, nargs="+", default=[0, 0], metavar="N",
                    help=_("hall order of left/right motor: 0..5 = UVW UWV VUW VWU WUV WVU "
                           "(split board: one value, 0..5 = ABC ACB BAC BCA CAB CBA)"))
    sp.add_argument("--swap", action="store_true",
                    help=_("swap hall connectors between motors (with --search: try only this case)"))
    sp.add_argument("--search", action="store_true", help=_("try all orders and assignments (12 pulses)"))
    sp.add_argument("--motor", choices=["L", "R"], help=_("which motor to spin: L or R (not for split boards)"))
    sp.add_argument("--save", action="store_true",
                    help=_("with --search: store the found hall order in the board file"))
    sp.add_argument("--rpm-max", type=int, default=60, help=_("autostop above this speed (default 60)"))
    bo = sub.add_parser("board", help=_("board descriptions (boards/*.toml)"))
    bo.add_argument("action", choices=["list", "show", "new", "set", "header"])
    bo.add_argument("name", nargs="?")
    bo.add_argument("kv", nargs="*", metavar=_("key=value"))
    bo.add_argument("--from", dest="base", help=_("for new: the board to start from (default stm32)"))
    cb = sub.add_parser("calibrate-battery", help=_("battery voltage calibration into the board file"))
    cb.add_argument("--volts", type=float, required=True, help=_("actual voltage now (PSU/multimeter), V"))
    co = sub.add_parser("config", help=_("show or change settings"))
    co.add_argument("key", nargs="?", choices=list(config.KEYS))
    co.add_argument("value", nargs="?")
    sub.add_parser("doctor", help=_("check the environment and ST-Link"))
    tl = sub.add_parser("tools", help=_("external programs: list, or install the pinned xPack builds into tools/"))
    tl.add_argument("action", choices=["list", "install"])
    tl.add_argument("packages", nargs="*", metavar=_("PACKAGE"), help=_("gcc, openocd, make (Windows); default: all for this system"))
    tl.add_argument("--force", action="store_true", help=_("reinstall even if present"))
    ex = sub.add_parser("explain", help=_("analyse a log"))
    ex.add_argument("logfile", nargs="?", type=existing_file)
    t = sub.add_parser("test", help=_("self-test of running FOC firmware"))
    t.add_argument("--elf", type=existing_file,
                   help=_("firmware ELF (default: the last one flashed into this board)"))
    m = sub.add_parser("monitor", help=_("live FOC firmware state"))
    m.add_argument("--elf", type=existing_file)
    m.add_argument("--time", type=float, default=3600, help=_("duration, s"))
    m.add_argument("--interval", type=float, default=0.3, help=_("pause between reads, s"))
    return ap


def _pre_lang(argv: list[str], cfg: dict) -> str:
    for i, a in enumerate(argv):
        if a == "--lang" and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--lang="):
            return a.split("=", 1)[1]
    return cfg.get("lang", "en")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):     # Windows pipes default to cp1252: Cyrillic and ✔ would fail
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    cfg = config.load()
    i18n.setup(_pre_lang(sys.argv[1:], cfg))
    # imported after the language is set: some modules build translated tables at import time
    from hf import bench, boardcmd, boards as boardsmod, build as buildmod, chip as chipmod, diag, identify, log, ocd
    from hf import setupcmd, tools

    args = build_parser(cfg).parse_args()
    log.setup(args.cmd, args.verbose)
    if args.cmd == "config":
        if args.key and args.value is not None:
            log.info(_("Saved: {path}").format(path=config.save(args.key, args.value)))
            return 0
        log.info(_("Settings file: {path}").format(path=config.path()))
        cur = config.load()
        for k in config.KEYS:
            log.info(f"  {k:8} = {cur.get(k, '—')}")
        return 0
    if args.cmd == "profiles":
        log.info(buildmod.list_profiles())
        return 0
    def build_setup(s, extra=None, extra_unset=()) -> int:
        """Build every firmware of a setup (Gen2.x: master and slave) with its options."""
        try:
            for prof in s.build_profiles():
                sets, unsets = s.edits(prof)
                sets.update(extra or {})
                buildmod.build(prof, s.board, foc_dir=args.foc_dir.expanduser(), gen2_dir=args.gen2_dir.expanduser(),
                               extra_set=sets, extra_unset=unsets + list(extra_unset), tag=s.name)
            return 0
        except buildmod.BuildError as e:
            log.error(str(e))
            return 1

    if args.cmd == "setup":
        try:
            if args.show:
                s = setupcmd.load(args.name or "")
                log.info(setupcmd.dumps(s).rstrip())
                for prof in s.build_profiles():
                    sets, unsets = s.edits(prof)
                    log.info(_("config.h for {profile}:").format(profile=prof))
                    for k, v in sets.items():
                        log.info(f"  #define {k} {v}".rstrip())
                    for k in unsets:
                        log.info(f"  // #define {k}")
                return 0
            args.foc_dir, args.gen2_dir = buildmod.DEFAULT_FOC_DIR, buildmod.DEFAULT_GEN2_DIR
            if "foc_dir" in cfg:
                args.foc_dir = Path(cfg["foc_dir"])
            if "gen2_dir" in cfg:
                args.gen2_dir = Path(cfg["gen2_dir"])
            return setupcmd.Menu().run(args.name, build_setup)
        except (setupcmd.SetupError, boardsmod.BoardError) as e:
            log.error(str(e))
            return 1
        except (EOFError, KeyboardInterrupt):
            log.info("")
            return 1
    if args.cmd == "build":
        extra = buildmod.parse_quick(args)
        for kv in args.set:
            if "=" not in kv:
                log.error(_("--set expects NAME=VALUE, got {value!r}").format(value=kv))
                return 1
            k, v = kv.split("=", 1)
            extra[k.strip()] = v.strip()
        if args.setup:
            if args.profile or args.board or args.legacy_variant:
                log.error(_("--setup already names the board and the handles: no PROFILE, --board, --legacy-variant"))
                return 1
            try:
                s = setupcmd.load(args.setup)
            except setupcmd.SetupError as e:
                log.error(str(e))
                return 1
            return build_setup(s, extra, args.unset)
        if not args.profile or not args.board:
            log.error(_("build needs PROFILE and --board, or --setup NAME"))
            return 1
        try:
            buildmod.build(args.profile, args.board, foc_dir=args.foc_dir.expanduser(),
                           gen2_dir=args.gen2_dir.expanduser(), extra_set=extra,
                           extra_unset=args.unset, tag=args.tag, legacy_variant=args.legacy_variant)
            return 0
        except buildmod.BuildError as e:
            log.error(str(e))
            return 1
    if args.cmd == "doctor":
        return diag.doctor()
    if args.cmd == "tools":
        if args.action == "list":
            log.info(_("Programs ({plat}); tools/ is searched first, then PATH:").format(plat=tools.plat()))
            for key, ver, path in tools.status():
                log.info(f"  {key:8} xPack {ver:12} {path or tools.hint(tools.PACKAGES[key]['provides'][0])}")
            return 0
        try:
            tools.install(args.packages or tools.needed(), force=args.force)
            return 0
        except (tools.ToolsError, OSError) as e:
            log.error(str(e))
            return 1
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
        if args.cmd == "probe":
            diag.probe_hints(chip)
        if args.cmd == "identify":
            if chip.family == "gd32f130":
                from hf import identify_gen2
                gen2 = Path(cfg["gen2_dir"]).expanduser() if "gen2_dir" in cfg else buildmod.DEFAULT_GEN2_DIR
                return identify_gen2.identify(chip, gen2)
            return identify.identify(chip)
        if args.cmd == "backup":
            chipmod.backup(chip, args.output, args.backup_dir)
        elif args.cmd == "unlock":
            chipmod.unlock(chip, assume_yes=args.yes)
            if args.flash:
                chip = chipmod.wait_power_cycle()
                log.info(chip.describe() + "\n")
                if chip.rdp:
                    log.error(_("read protection is still on after the power cycle"))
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
                diag.record_flash(chip, args.file)     # matches: remember what this board runs
                log.info(_("Recorded in the flashed boards list (test/monitor will find the ELF)."))
        elif args.cmd == "test":
            return diag.print_tests(diag.run_tests(chip, args.elf))
        elif args.cmd == "spin" and chip.family == "gd32f130":
            from hf import bench_gen2
            if args.search:
                return bench_gen2.search(chip, args.throttle, args.time, rpm_max=args.rpm_max)
            return bench_gen2.spin(chip, args.throttle, args.time, args.perm[0], rpm_max=args.rpm_max)
        elif args.cmd == "spin":
            if args.motor is None or len(args.perm) != 2:
                log.error(_("spin: give --motor L|R and --perm L R"))
                return 1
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
        log.error(_("interrupted by the user"))
        return 130


if __name__ == "__main__":
    sys.exit(main())
