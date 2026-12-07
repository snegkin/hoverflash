"""Команды board / calibrate-battery и запись результатов перебора Холлов в файл платы."""

import statistics
import time

from . import boards as boardsmod, log, ocd
from .chip import Chip
from .diag import find_elf, symbols, elf_matches_flash

PERM_TUPLES = [(0, 1, 2), (0, 2, 1), (1, 0, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0)]   # как в BENCH_CMD
ADC_BATT1_INDEX = 6     # adc_buf_t: dcr, dcl, rlA, rlB, rrB, rrC, batt1, ...


def cmd_board(action: str, name: str | None, args: list[str], base: str | None) -> int:
    if action == "list":
        for b in boardsmod.all_boards():
            log.info(f"  {b.name:10} {b.title}")
        return 0
    if not name:
        log.error("укажите имя платы")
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
            log.error(f"плата {name} уже есть: {boardsmod.path_of(name)}")
            return 1
        b = boardsmod.load(base or "stm32")
        b.name, b.variant, b.path = name, None, None
        b.title = f"{name} (на основе {base or 'stm32'})"
        b.notes = f"создана {time.strftime('%Y-%m-%d')} из {base or 'stm32'}; выводы проверить (identify, spin --search)"
        for kv in args:
            _set(b, kv)
        log.info(f"Создано: {boardsmod.save(b)}")
        return 0
    if action == "set":
        b = boardsmod.load(name)
        if b.variant is not None:
            log.info(f"Плата {name} соответствует BOARD_VARIANT={b.variant}: после правки сборка будет отличаться "
                     "от варианта FOC — это нормально, сверка --legacy-variant станет неприменима.")
            b.variant = None
        for kv in args:
            _set(b, kv)
        log.info(f"Сохранено: {boardsmod.save(b)}\nПересоберите и прошейте прошивку, чтобы изменения вступили в силу.")
        return 0
    log.error(f"неизвестное действие {action}")
    return 1


def _set(b, kv: str) -> None:
    if "=" not in kv:
        raise boardsmod.BoardError(f"ожидается ключ=значение, получено {kv!r}")
    k, v = kv.split("=", 1)
    boardsmod.set_value(b, k.strip(), v.strip())
    log.info(f"  {k.strip()} = {v.strip()}")


def _flashed_board(chip: Chip):
    elf, meta = find_elf(chip, None)
    name = meta.get("board")
    if not name:
        raise SystemExit("неизвестно, для какой платы собрана прошивка (нет поля board) — пересоберите и прошейте")
    return elf, meta, boardsmod.load(name)


def calibrate_battery(chip: Chip, volts: float, samples: int = 20) -> int:
    """Снять показание АЦП батареи у работающей FOC и записать калибровку в файл платы."""
    elf, meta, b = _flashed_board(chip)
    if not elf_matches_flash(elf):
        raise SystemExit("Флеш не совпадает с записанной прошивкой — перепрошейте.")
    sy = symbols(elf)
    addr = sy["adc_buffer"] + 2 * ADC_BATT1_INDEX
    body = "\n".join(f"tryN B{i} 0x{addr:08x} 16 1\nsleep 20" for i in range(samples))
    raw = ocd.run(body)
    vals = [int(raw[f"B{i}"], 0) for i in range(samples) if raw.get(f"B{i}", "ERR") != "ERR"]
    if len(vals) < samples // 2:
        raise SystemExit("не удалось прочитать АЦП батареи")
    adc = round(statistics.mean(vals))
    spread = max(vals) - min(vals)
    log.info(f"Плата {b.name}: АЦП батареи {adc} (разброс {spread}) при {volts:.2f} В; "
             f"было {b.bat_adc} при {b.bat_voltage:.2f} В")
    log.info(f"  старая калибровка показала бы {b.bat_voltage * adc / b.bat_adc:.2f} В (ошибка "
             f"{b.bat_voltage * adc / b.bat_adc - volts:+.2f} В)")
    if (b.bat_voltage, b.bat_adc) != (volts, adc):
        b.variant = None          # калибровка отличается от варианта FOC
    b.bat_voltage, b.bat_adc = volts, adc
    log.info(f"Сохранено: {boardsmod.save(b)}\nПересоберите и прошейте прошивку, чтобы калибровка вступила в силу.")
    return 0


def save_hall_search(chip: Chip, side: int, perm_index: int, swap: bool) -> None:
    _elf, _meta, b = _flashed_board(chip)
    changes = boardsmod.apply_hall_search(b, side, PERM_TUPLES[perm_index], swap)
    b.variant = None
    b.notes = (b.notes + "; " if b.notes else "") + f"Холлы {'левого' if side == 0 else 'правого'} моста найдены " \
              f"spin --search {time.strftime('%Y-%m-%d')}"
    p = boardsmod.save(b)
    log.info(f"\nЗаписано в {p}:\n  " + "\n  ".join(changes) +
             f"\nДальше: hoverflash.py build bench --board {b.name} && hoverflash.py flash firmware/bench_{b.name}.bin,\n"
             f"затем проверка без подстановок: hoverflash.py spin --motor {'L' if side == 0 else 'R'}")
