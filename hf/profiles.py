"""Профили сборки прошивки FOC под разные варианты управления.

Каждый профиль: вариант FOC + правки config.h.
  set   — {ИМЯ: значение}: строки '#define ИМЯ ...' (в т.ч. закомментированные) заменяются на
          '#define ИМЯ значение'; значение "" — просто включить флаг.
  unset — [ИМЯ, ...]: все '#define ИМЯ' закомментировать.
"""

PROFILES = {
    "hovercar": {
        "variant": "VARIANT_HOVERCAR",
        "title": "Газ + тормоз (Холл), задний ход двойным нажатием тормоза, торможение при отпускании газа",
        "wiring": "Левый кабель гироплаты: тормоз → PA2 (вход 1), газ → PA3 (вход 2), питание ручек 3.3 В (НЕ 15 В!).",
        "set": {},
        "unset": ["SIDEBOARD_SERIAL_USART3", "FEEDBACK_SERIAL_USART3", "DUAL_INPUTS"],
    },
    "hovercar-ebrake": {
        "variant": "VARIANT_HOVERCAR",
        "title": "Как hovercar, но режим по моменту + настраиваемый электротормоз при отпускании газа",
        "wiring": "Как hovercar.",
        "set": {"CTRL_MOD_REQ": "TRQ_MODE", "ELECTRIC_BRAKE_ENABLE": "",
                "ELECTRIC_BRAKE_MAX": "100", "ELECTRIC_BRAKE_THRES": "120"},
        "unset": ["SIDEBOARD_SERIAL_USART3", "FEEDBACK_SERIAL_USART3", "DUAL_INPUTS"],
    },
    "bench": {
        "variant": "VARIANT_HOVERCAR",
        "title": "СТЕНД: газ и порядок Холлов задаются командой spin через отладчик, ручки игнорируются. "
                 "Не для езды",
        "wiring": "Ручки не нужны. Колёса в воздухе, ЛБП с ограничением тока 1-2 А.",
        "set": {"BENCH_CMD": "", "I_MOT_MAX": "3"},
        "unset": ["SIDEBOARD_SERIAL_USART3", "FEEDBACK_SERIAL_USART3", "DUAL_INPUTS"],
    },
    "throttle-only": {
        "variant": "VARIANT_ADC",
        "title": "Одна ручка газа (Холл/потенциометр), только вперёд, торможение при отпускании",
        "wiring": "Левый кабель гироплаты: газ → PA3 (вход 2), питание ручки 3.3 В (НЕ 15 В!). Вход 1 отключён.",
        "set": {"PRI_INPUT1": "0, 0, 0, 4095, 0"},
        "unset": [],
    },
}

# Быстрые опции командной строки -> define
QUICK = {
    "cells": ("BAT_CELLS", int),          # число банок батареи (10S = 36 В)
    "imax": ("I_MOT_MAX", int),           # ток мотора, А
    "nmax": ("N_MOT_MAX", int),           # обороты, об/мин
    "mode": ("CTRL_MOD_REQ", {"vlt": "VLT_MODE", "trq": "TRQ_MODE", "spd": "SPD_MODE"}),
}

BOARDS = {
    # имя: (BOARD_VARIANT, описание)
    "stm32": (0, "STM32F103RCT6 (стандартная плата)"),
    "gd32": (0, "GD32F103RCT6 (та же разводка, что stm32)"),
    "at32": (2, "AT32F403 (самоподхват PC9, пищалка PA15, светодиод PC14; Холлы PB3-5 / PC10-12 — проверено с моторами)"),
    "alt1": (1, "вариант 1 FOC (самоподхват PC15, кнопка PB9, пищалка PC13, батарея PA1) — не проверялся на наших платах"),
    "gd32b": (3, "GD32F103, другая разводка (самоподхват PC13, кнопка PC14, пищалка PC15, батарея PC0; "
                 "Холлы: длинный кабель -> левый мост, короткий -> правый — проверено с моторами)"),
}
