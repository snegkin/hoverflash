"""Определение разводки платы по настройке выводов работающей прошивки.

Только чтение регистров периферии, ядро не останавливается. Работает и при включённой
защите от чтения: защита закрывает флеш, но не регистры GPIO/таймеров/АЦП.
Сравнивает режимы выводов (выход / вход / аналог / альт. функция) с известными
разводками FOC (BOARD_VARIANT 0-3).
"""

import json
import time
from dataclasses import dataclass, field

from . import LOG_DIR, log, ocd
from .chip import Chip

PORTS = {"A": 0x40010800, "B": 0x40010C00, "C": 0x40011000, "D": 0x40011400}
RESET_CR = 0x44444444

REGS = {
    "APB2EN": 0x40021018, "AFIO_MAPR": 0x40010004,
    "TIM1_CR1": 0x40012C00, "TIM1_CCER": 0x40012C20, "TIM1_BDTR": 0x40012C44,
    "TIM8_CR1": 0x40013400, "TIM8_CCER": 0x40013420, "TIM8_BDTR": 0x40013444,
}
for _p, _b in PORTS.items():
    REGS.update({f"GPIO{_p}_CRL": _b, f"GPIO{_p}_CRH": _b + 4, f"GPIO{_p}_IDR": _b + 8, f"GPIO{_p}_ODR": _b + 12})
for _n, _b in (("ADC1", 0x40012400), ("ADC2", 0x40012800), ("ADC3", 0x40013C00)):
    REGS.update({f"{_n}_CR2": _b + 0x08, f"{_n}_SQR1": _b + 0x2C, f"{_n}_SQR2": _b + 0x30,
                 f"{_n}_SQR3": _b + 0x34, f"{_n}_JSQR": _b + 0x38})

# канал АЦП -> вывод (STM32F103/GD32F103/AT32F403, корпус 64 вывода)
ADC_PIN = {**{c: f"PA{c}" for c in range(8)}, 8: "PB0", 9: "PB1", **{10 + i: f"PC{i}" for i in range(6)}}

PWM = ["PA8", "PA9", "PA10", "PB13", "PB14", "PB15", "PC6", "PC7", "PC8", "PA7", "PB0", "PB1"]
PHASE_CUR = ["PA0", "PC3", "PC4", "PC5"]
HALLS_STD = ["PB5", "PB6", "PB7", "PC10", "PC11", "PC12"]


@dataclass
class Variant:
    num: int
    title: str
    boards: list[str]
    pins: dict[str, tuple[str, str]]          # вывод -> (ожидаемый режим, назначение)
    mcu: str | None = None                    # если разводка привязана к семейству МК


def _v(num, title, boards, latch, buzzer, button, vbat, halls, dc, extra=None, mcu=None):
    pins = {p: ("af", "ШИМ") for p in PWM}
    pins.update({p: ("analog", "ток фазы") for p in PHASE_CUR})
    pins.update({p: ("analog", "ток звена") for p in dc})
    pins.update({p: ("in", "датчик Холла") for p in halls})
    pins[latch] = ("latch", "самоподхват")
    pins[buzzer] = ("out", "пищалка")
    pins[button] = ("in", "кнопка")
    pins[vbat] = ("analog", "батарея")
    pins.update(extra or {})
    return Variant(num, title, boards, pins, mcu)


VARIANTS = [
    _v(0, "стандартная плата FOC", ["stm32", "gd32"], latch="PA5", buzzer="PA4", button="PA1",
       vbat="PC2", halls=HALLS_STD, dc=["PC0", "PC1"]),
    _v(1, "вариант 1 FOC", ["alt1"], latch="PC15", buzzer="PC13", button="PB9",
       vbat="PA1", halls=HALLS_STD, dc=["PC0", "PC1"]),
    _v(2, "плата на AT32F403", ["at32"], latch="PC9", buzzer="PA15", button="PA1",
       vbat="PC2", halls=["PB3", "PB4", "PB5", "PC10", "PC11", "PC12"], dc=["PC0", "PC1"], extra={"PC14": ("out", "светодиод")}, mcu="at32f403"),
    _v(3, "GD32-плата с другой разводкой", ["gd32b"], latch="PC13", buzzer="PC15", button="PC14",
       vbat="PC0", halls=["PB6", "PB7", "PB8", "PC9", "PC10", "PA12"], dc=["PA1", "PC2"]),
]
# вес совпадения: выходы, аналог и альт. функции настраиваются намеренно; «вход» — состояние после сброса
# «latch» — выход, на котором при включённой плате 1 (иначе плата бы выключилась): отличает
# разводки, где те же выводы поменяны ролями (самоподхват/пищалка).
# Вход, настроенный прошивкой как выход/альт. функция, — явное противоречие: вес как у выхода.
WEIGHT = {"latch": 4, "out": 3, "analog": 2, "af": 1, "in": 1}


def mode_of(nib: int) -> str:
    mode, cnf = nib & 3, nib >> 2
    if mode == 0:
        return ("analog", "in", "in", "?")[cnf]
    return ("out", "out_od", "af", "af_od")[cnf]


@dataclass
class Board:
    regs: dict[str, int]
    pin_mode: dict[str, str] = field(default_factory=dict)
    adc_channels: set[int] = field(default_factory=set)

    def blank(self) -> bool:
        return all(self.regs.get(f"GPIO{p}_{r}") == RESET_CR for p in "ABC" for r in ("CRL", "CRH"))


def read_board() -> Board:
    body = "\n".join(f"try32 {k} 0x{a:08x}" for k, a in REGS.items())
    raw = ocd.run(body)
    regs = {k: int(raw[k], 16) for k in REGS if raw.get(k, "ERR") != "ERR"}
    b = Board(regs)
    for p in PORTS:
        for half, off in (("CRL", 0), ("CRH", 8)):
            v = regs.get(f"GPIO{p}_{half}")
            if v is None:
                continue
            for i in range(8):
                b.pin_mode[f"P{p}{off + i}"] = mode_of((v >> (4 * i)) & 0xF)
    for adc in ("ADC1", "ADC2", "ADC3"):
        if not regs.get(f"{adc}_CR2", 0) & 1:          # АЦП не включён
            continue
        sqr1, sqr2, sqr3 = (regs.get(f"{adc}_SQR{i}", 0) for i in (1, 2, 3))
        n = ((sqr1 >> 20) & 0xF) + 1
        seq = [(sqr3 >> (5 * i)) & 0x1F for i in range(6)] + [(sqr2 >> (5 * i)) & 0x1F for i in range(6)] + \
              [(sqr1 >> (5 * i)) & 0x1F for i in range(4)]
        b.adc_channels.update(seq[:n])
        jsqr = regs.get(f"{adc}_JSQR", 0)
        jl = ((jsqr >> 20) & 3) + 1
        b.adc_channels.update(((jsqr >> (5 * i)) & 0x1F) for i in range(4 - jl, 4))
    return b


def odr_bit(board: Board, pin: str) -> int | None:
    v = board.regs.get(f"GPIO{pin[1]}_ODR")
    return None if v is None else (v >> int(pin[2:])) & 1


def _matches(board: Board, pin: str, want: str) -> bool:
    got = board.pin_mode.get(pin)
    if want == "latch":
        return got in ("out", "out_od") and odr_bit(board, pin) == 1
    if want == "out":
        return got in ("out", "out_od")
    if want == "af":
        return got in ("af", "af_od")
    if want == "analog":
        # аналоговый режим вывода или канал включён в последовательность АЦП
        ch = next((c for c, p in ADC_PIN.items() if p == pin), None)
        return got == "analog" or (ch is not None and ch in board.adc_channels)
    return got == "in"


def score(board: Board, var: Variant) -> tuple[float, list[tuple[str, str, str, bool]]]:
    total = got = 0
    rows = []
    for pin, (want, role) in var.pins.items():
        ok = _matches(board, pin, want)
        w = WEIGHT[want]
        if want == "in" and board.pin_mode.get(pin) not in ("in", None):
            w = WEIGHT["out"]
        total += w
        got += w if ok else 0
        rows.append((pin, role, want, ok))
    return got / total, rows


def identify(chip: Chip) -> int:
    if chip.core == "Cortex-M0":
        log.info("Ядро Cortex-M0: это, скорее всего, плата из двух половин (Gen2, GD32F130/STM32F030 и т.п.).\n"
                 "hoverboard-firmware-hack-FOC для неё не подходит — см. RoboDurden/Hoverboard-Firmware-Hack-Gen2.x.")
        return 1
    b = read_board()
    out = LOG_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}_identify_{chip.uid or 'nouid'}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"chip": chip.name, "uid": chip.uid, "regs": {k: f"0x{v:08x}" for k, v in b.regs.items()},
                               "adc_channels": sorted(b.adc_channels)}, indent=2))
    log.debug(f"Регистры сохранены: {out}")

    if b.blank():
        log.info("Все выводы в состоянии после сброса — прошивка не запущена (МК стёрт, или плату включили\n"
                 "удержанием кнопки без прошивки). Разводку определить нельзя: нужна работающая прошивка.")
        return 1

    tim_on = [t for t in ("TIM1", "TIM8") if b.regs.get(f"{t}_CR1", 0) & 1]
    log.info(f"Таймеры ШИМ включены: {', '.join(tim_on) or 'нет'};  "
             f"каналы АЦП в работе: {', '.join(f'{c}({ADC_PIN.get(c, '?')})' for c in sorted(b.adc_channels)) or 'нет'}\n")

    results = sorted(((score(b, v), v) for v in VARIANTS), key=lambda x: -x[0][0])
    log.info("Совпадение с известными разводками:")
    for (s, _rows), v in results:
        note = ""
        if v.mcu and v.mcu != chip.family:
            note = "  (разводка для другого МК)"
        log.info(f"  вариант {v.num}  {s * 100:5.1f}%  {v.title}{note}")

    (best_s, rows), best = results[0]
    second = results[1][0][0]
    latch_ok = next(ok for pin, role, want, ok in rows if role == "самоподхват")
    log.info(f"\nВариант {best.num} подробно:")
    for pin, role, want, ok in rows:
        if role in ("ШИМ", "ток фазы"):
            continue
        got = b.pin_mode.get(pin, "?")
        if want == "latch":
            want, got = "out=1", f"{got}={odr_bit(b, pin)}"
        log.info(f"  {'✔' if ok else '✘'} {pin:5} {role:13} ожидается {want:6} есть {got}")
    pwm_ok = sum(ok for pin, role, want, ok in rows if role == "ШИМ")
    log.info(f"  ШИМ-выводы в режиме альт. функции: {pwm_ok}/{len(PWM)}")

    confident = best_s >= 0.9 and best_s - second >= 0.1 and latch_ok
    if confident and (not best.mcu or best.mcu == chip.family):
        boards = " или ".join(f"--board {x}" for x in best.boards)
        log.info(f"\nИтог: ВАРИАНТ {best.num} ({best.title}). Сборка: hoverflash.py build ПРОФИЛЬ {boards}")
        if best.num == 3:
            log.info("  Вариант 3 проверен с моторами на одной плате; на новой плате первые запуски —\n"
                     "  стендовой прошивкой (build bench + spin --search).")
        return 0
    log.info("\nИтог: разводка НЕ совпадает уверенно ни с одним известным вариантом. Прошивать FOC нельзя,\n"
             "пока не найдены выводы. Кандидаты по настройке выводов:")
    outs = [p for p, m in sorted(b.pin_mode.items()) if m in ("out", "out_od") and p not in PWM]
    ana = [p for p, m in sorted(b.pin_mode.items()) if m == "analog"]
    log.info(f"  выходы (самоподхват, пищалка, светодиод): {', '.join(outs) or '—'}\n"
             f"  аналоговые (токи, батарея):              {', '.join(ana) or '—'}\n"
             f"  регистры сохранены в {out}")
    return 2
