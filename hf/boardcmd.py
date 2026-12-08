"""board / calibrate-battery commands and storing hall search results in the board file."""

import statistics
import struct
import time

from . import boards as boardsmod, log, ocd
from .chip import Chip
from .diag import find_elf, symbols, elf_matches_flash
from .i18n import _

PERM_TUPLES = [(0, 1, 2), (0, 2, 1), (1, 0, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0)]   # as in BENCH_CMD
ADC_BATT1_INDEX = 6     # adc_buf_t: dcr, dcl, rlA, rlB, rrB, rrC, batt1, ...
GEN2_VBATT_INDEX = 0    # Gen2.x adc_buf_t: v_batt, current_dc, ...


def cmd_board(action: str, name: str | None, args: list[str], base: str | None) -> int:
    if action == "list":
        for b in boardsmod.all_boards():
            log.info(f"  {b.name:10} {b.title}")
        return 0
    if not name:
        log.error(_("give a board name"))
        return 1
    if action == "show":
        b = boardsmod.load(name)
        log.info(boardsmod.dumps(b).rstrip())
        return 0
    if action == "header":
        log.info(boardsmod.header(boardsmod.load(name)).rstrip())
        return 0
    if action == "new":
        if boardsmod.path_of(name).exists():
            log.error(_("board {name} already exists: {path}").format(name=name, path=boardsmod.path_of(name)))
            return 1
        b = boardsmod.load(base or "stm32")
        b.name, b.variant, b.path = name, None, None
        b.title = f"{name} (based on {base or 'stm32'})"
        b.notes = f"created {time.strftime('%Y-%m-%d')} from {base or 'stm32'}; verify the pins (identify, spin --search)"
        for kv in args:
            _set(b, kv)
        log.info(_("Created: {path}").format(path=boardsmod.save(b)))
        return 0
    if action == "set":
        b = boardsmod.load(name)
        if b.variant is not None:
            log.info(_("Board {name} matches BOARD_VARIANT={variant}: after the edit the build will differ from the "
                       "FOC variant — that is fine, --legacy-variant comparison no longer applies.").format(name=name, variant=b.variant))
            b.variant = None
        for kv in args:
            _set(b, kv)
        log.info(_("Saved: {path}\nRebuild and flash the firmware for the changes to take effect.").format(path=boardsmod.save(b)))
        return 0
    log.error(_("unknown action {action}").format(action=action))
    return 1


def _set(b, kv: str) -> None:
    if "=" not in kv:
        raise boardsmod.BoardError(_("key=value expected, got {value!r}").format(value=kv))
    k, v = kv.split("=", 1)
    boardsmod.set_value(b, k.strip(), v.strip())
    log.info(f"  {k.strip()} = {v.strip()}")


def _flashed_board(chip: Chip):
    elf, meta = find_elf(chip, None)
    name = meta.get("board")
    if not name:
        raise SystemExit(_("unknown which board the firmware was built for (no board field) — rebuild and flash"))
    return elf, meta, boardsmod.load(name)


def calibrate_battery(chip: Chip, volts: float, samples: int = 20) -> int:
    """Read the battery ADC of running FOC / Gen2.x and store the calibration in the board file."""
    elf, meta, b = _flashed_board(chip)
    if not elf_matches_flash(elf):
        raise SystemExit(_("The flash does not match the recorded firmware — reflash it."))
    sy = symbols(elf)
    addr = sy["adc_buffer"] + 2 * (GEN2_VBATT_INDEX if b.firmware == "gen2" else ADC_BATT1_INDEX)
    body = "\n".join(f"tryN B{i} 0x{addr:08x} 16 1\nsleep 20" for i in range(samples))
    raw = ocd.run(body)
    vals = [int(raw[f"B{i}"], 0) for i in range(samples) if raw.get(f"B{i}", "ERR") != "ERR"]
    if len(vals) < samples // 2:
        raise SystemExit(_("could not read the battery ADC"))
    adc = round(statistics.mean(vals))
    spread = max(vals) - min(vals)
    log.info(_("Board {name}: battery ADC {adc} (spread {spread}) at {volts:.2f} V; was {old_adc} at {old_v:.2f} V").format(
        name=b.name, adc=adc, spread=spread, volts=volts, old_adc=b.bat_adc, old_v=b.bat_voltage))
    if b.firmware == "gen2" and not b.bat_set and "batteryVoltage" in sy:
        shown = ocd.run(f"tryN V 0x{sy['batteryVoltage']:08x} 32 1").get("V", "ERR")
        if shown != "ERR":
            old = struct.unpack("<f", struct.pack("<I", int(shown, 0)))[0]
            log.info(_("  the firmware shows {v:.2f} V (error {err:+.2f} V)").format(v=old, err=old - volts))
    else:
        old = b.bat_voltage * adc / b.bat_adc
        log.info(_("  the old calibration would show {v:.2f} V (error {err:+.2f} V)").format(v=old, err=old - volts))
    if (b.bat_voltage, b.bat_adc) != (volts, adc):
        b.variant = None          # the calibration differs from the FOC variant
    b.bat_voltage, b.bat_adc, b.bat_set = volts, adc, True
    log.info(_("Saved: {path}\nRebuild and flash the firmware for the calibration to take effect.").format(path=boardsmod.save(b)))
    return 0


def save_hall_search(chip: Chip, side: int, perm_index: int, swap: bool) -> None:
    _elf, _meta, b = _flashed_board(chip)
    changes = boardsmod.apply_hall_search(b, side, PERM_TUPLES[perm_index], swap)
    b.variant = None
    b.notes = (b.notes + "; " if b.notes else "") + \
        f"{'left' if side == 0 else 'right'} bridge halls found by spin --search {time.strftime('%Y-%m-%d')}"
    p = boardsmod.save(b)
    log.info(_("\nStored in {path}:\n  {changes}\nNext: hoverflash.py build bench --board {board} && "
               "hoverflash.py flash firmware/bench_{board}.bin,\nthen check without overrides: "
               "hoverflash.py spin --motor {motor}").format(path=p, changes="\n  ".join(changes), board=b.name,
                                                            motor="L" if side == 0 else "R"))
