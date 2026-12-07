"""Описания плат (boards/<имя>.toml) и генерация board_custom.h для FOC (BOARD_CUSTOM).

Файл платы — единственный источник разводки: сборка, test/monitor (самоподхват, кнопка),
identify (сигнатура выводов), spin --save и calibrate-battery пишут/читают его.
"""

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import ROOT

BOARDS_DIR = ROOT / "boards"
PIN_RE = re.compile(r"^P([A-E])(\d{1,2})$")
# канал АЦП по выводу (STM32F103/GD32F103/AT32F403, корпус 64 вывода)
ADC_CHANNEL = {**{f"PA{i}": i for i in range(8)}, "PB0": 8, "PB1": 9, **{f"PC{i}": 10 + i for i in range(6)}}

# ШИМ и датчики тока фаз одинаковы у всех известных одноплатных плат (TIM8 — левый мост, TIM1 — правый)
STD_TIMERS = """\
#define LEFT_TIM TIM8
#define LEFT_TIM_U CCR1
#define LEFT_TIM_UH_PIN GPIO_PIN_6
#define LEFT_TIM_UH_PORT GPIOC
#define LEFT_TIM_UL_PIN GPIO_PIN_7
#define LEFT_TIM_UL_PORT GPIOA
#define LEFT_TIM_V CCR2
#define LEFT_TIM_VH_PIN GPIO_PIN_7
#define LEFT_TIM_VH_PORT GPIOC
#define LEFT_TIM_VL_PIN GPIO_PIN_0
#define LEFT_TIM_VL_PORT GPIOB
#define LEFT_TIM_W CCR3
#define LEFT_TIM_WH_PIN GPIO_PIN_8
#define LEFT_TIM_WH_PORT GPIOC
#define LEFT_TIM_WL_PIN GPIO_PIN_1
#define LEFT_TIM_WL_PORT GPIOB

#define RIGHT_TIM TIM1
#define RIGHT_TIM_U CCR1
#define RIGHT_TIM_UH_PIN GPIO_PIN_8
#define RIGHT_TIM_UH_PORT GPIOA
#define RIGHT_TIM_UL_PIN GPIO_PIN_13
#define RIGHT_TIM_UL_PORT GPIOB
#define RIGHT_TIM_V CCR2
#define RIGHT_TIM_VH_PIN GPIO_PIN_9
#define RIGHT_TIM_VH_PORT GPIOA
#define RIGHT_TIM_VL_PIN GPIO_PIN_14
#define RIGHT_TIM_VL_PORT GPIOB
#define RIGHT_TIM_W CCR3
#define RIGHT_TIM_WH_PIN GPIO_PIN_10
#define RIGHT_TIM_WH_PORT GPIOA
#define RIGHT_TIM_WL_PIN GPIO_PIN_15
#define RIGHT_TIM_WL_PORT GPIOB

#define LEFT_U_CUR_PIN GPIO_PIN_0
#define LEFT_V_CUR_PIN GPIO_PIN_3
#define LEFT_U_CUR_PORT GPIOA
#define LEFT_V_CUR_PORT GPIOC
#define RIGHT_U_CUR_PIN GPIO_PIN_4
#define RIGHT_V_CUR_PIN GPIO_PIN_5
#define RIGHT_U_CUR_PORT GPIOC
#define RIGHT_V_CUR_PORT GPIOC
#define ADC_CH_RLA              ADC_CHANNEL_0
#define ADC_CH_RLB              ADC_CHANNEL_13
#define ADC_CH_RRB              ADC_CHANNEL_14
#define ADC_CH_RRC              ADC_CHANNEL_15
"""

PIN_FIELDS = {          # ключ в [pins] -> (назначение, нужен канал АЦП)
    "latch": ("самоподхват питания (выход, 1 = держать)", False),
    "button": ("кнопка питания (вход, 1 = нажата)", False),
    "buzzer": ("пищалка (выход)", False),
    "led": ("светодиод (выход; если нет — любой свободный вывод)", False),
    "charger": ("вход зарядки (с подтяжкой)", False),
    "vbat": ("напряжение батареи (АЦП)", True),
    "dc_left": ("ток звена левого моста (АЦП)", True),
    "dc_right": ("ток звена правого моста (АЦП)", True),
}
FEATURES = {
    "nojtag": ("BOARD_NOJTAG", "выводы JTAG (PA15, PB3, PB4) как обычные GPIO, SWD остаётся"),
    "buzzer_active": ("BOARD_BUZZER_ACTIVE", "активная пищалка (свой генератор): подавать уровень, а не меандр"),
    "cur_calib_zero_vector": ("BOARD_CUR_CALIB_ZERO_VECTOR",
                              "калибровать ток покоя при включённом мосте (AT32: иначе фантомный ток)"),
}


class BoardError(Exception):
    pass


@dataclass
class Board:
    name: str
    title: str
    pins: dict[str, str]
    hall_left: list[str]                 # U, V, W для левого моста (TIM8)
    hall_right: list[str]                # U, V, W для правого моста (TIM1)
    features: dict[str, bool] = field(default_factory=dict)
    bat_voltage: float = 39.70           # калибровка: напряжение, В
    bat_adc: int = 1492                  # ... и показание АЦП при нём
    invert_left: bool = False
    invert_right: bool = False
    mcu: str = ""                        # stm32f1 / gd32f1 / at32f403 — для подсказок
    variant: int | None = None           # соответствующий BOARD_VARIANT FOC (для сверки)
    notes: str = ""
    path: Path | None = None

    # --- проверка
    def validate(self) -> None:
        def pin(p, what):
            if not PIN_RE.match(p or ""):
                raise BoardError(f"{self.name}: {what}: '{p}' — не вывод вида PA5/PC13")
        for k in PIN_FIELDS:
            if k not in self.pins:
                raise BoardError(f"{self.name}: не задан вывод pins.{k} ({PIN_FIELDS[k][0]})")
            pin(self.pins[k], f"pins.{k}")
            if PIN_FIELDS[k][1] and self.pins[k] not in ADC_CHANNEL:
                raise BoardError(f"{self.name}: pins.{k} = {self.pins[k]} — у этого вывода нет канала АЦП")
        for side, h in (("hall_left", self.hall_left), ("hall_right", self.hall_right)):
            if len(h) != 3:
                raise BoardError(f"{self.name}: {side} — нужно три вывода U, V, W")
            for p in h:
                pin(p, side)
        used = {}
        for k, p in [*self.pins.items(), *(("hall_left", p) for p in self.hall_left),
                     *(("hall_right", p) for p in self.hall_right)]:
            if p in used and k not in ("led",):
                raise BoardError(f"{self.name}: вывод {p} занят дважды: {used[p]} и {k}")
            used[p] = k
        for f in self.features:
            if f not in FEATURES:
                raise BoardError(f"{self.name}: неизвестная особенность features.{f}; есть: {', '.join(FEATURES)}")

    def latch(self) -> tuple[str, int]:
        m = PIN_RE.match(self.pins["latch"])
        return m.group(1), int(m.group(2))

    def button(self) -> tuple[str, int]:
        m = PIN_RE.match(self.pins["button"])
        return m.group(1), int(m.group(2))


# ----------------------------------------------------------------------------- файлы

def path_of(name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        raise BoardError(f"недопустимое имя платы: {name!r}")
    return BOARDS_DIR / f"{name}.toml"


def load(name: str) -> Board:
    p = path_of(name)
    if not p.exists():
        raise BoardError(f"нет описания платы {name} ({p}); есть: {', '.join(names()) or '—'}")
    d = tomllib.loads(p.read_text())
    pins = dict(d.get("pins", {}))
    hl, hr = pins.pop("hall_left", []), pins.pop("hall_right", [])
    b = Board(name=name, title=d.get("title", name), pins=pins, hall_left=list(hl), hall_right=list(hr),
              features={k: bool(v) for k, v in d.get("features", {}).items()},
              bat_voltage=float(d.get("battery", {}).get("calib_voltage", 39.70)),
              bat_adc=int(d.get("battery", {}).get("calib_adc", 1492)),
              invert_left=bool(d.get("drive", {}).get("invert_left", False)),
              invert_right=bool(d.get("drive", {}).get("invert_right", False)),
              mcu=d.get("mcu", ""), variant=d.get("variant"), notes=d.get("notes", ""), path=p)
    b.validate()
    return b


def names() -> list[str]:
    return sorted(p.stem for p in BOARDS_DIR.glob("*.toml")) if BOARDS_DIR.exists() else []


def all_boards() -> list[Board]:
    return [load(n) for n in names()]


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def dumps(b: Board) -> str:
    out = [f"# Описание платы для hoverflash (сборка FOC с BOARD_CUSTOM). Правка: hoverflash.py board set {b.name} ...",
           f"title = {_q(b.title)}", f"mcu = {_q(b.mcu)}"]
    if b.variant is not None:
        out.append(f"variant = {b.variant}   # соответствующий BOARD_VARIANT FOC (сверка сборки)")
    if b.notes:
        out.append(f"notes = {_q(b.notes)}")
    out.append("\n[pins]")
    for k, (what, _adc) in PIN_FIELDS.items():
        out.append(f"{k:<10} = {_q(b.pins[k]):<8}  # {what}")
    out.append(f"hall_left  = [{', '.join(_q(p) for p in b.hall_left)}]   # U, V, W — левый мост (TIM8)")
    out.append(f"hall_right = [{', '.join(_q(p) for p in b.hall_right)}]   # U, V, W — правый мост (TIM1)")
    out.append("\n[features]")
    for k, (_m, what) in FEATURES.items():
        out.append(f"{k:<22} = {'true' if b.features.get(k) else 'false'}   # {what}")
    out.append("\n[battery]   # калибровка: hoverflash.py calibrate-battery --volts V")
    out.append(f"calib_voltage = {b.bat_voltage:.2f}")
    out.append(f"calib_adc     = {b.bat_adc}")
    out.append("\n[drive]     # направление: при газе вперёд левое колесо снаружи против часовой, правое по часовой")
    out.append(f"invert_left  = {'true' if b.invert_left else 'false'}")
    out.append(f"invert_right = {'true' if b.invert_right else 'false'}")
    return "\n".join(out) + "\n"


def save(b: Board) -> Path:
    b.validate()
    p = path_of(b.name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(dumps(b))
    b.path = p
    return p


# ----------------------------------------------------------------------------- правка

def set_value(b: Board, key: str, value: str) -> None:
    """key: latch / pins.latch / hall_left / features.nojtag / battery.calib_adc / invert_left / title ..."""
    k = key.split(".")[-1]

    def boolean(v):
        if v.lower() in ("1", "true", "yes", "да", "on"):
            return True
        if v.lower() in ("0", "false", "no", "нет", "off"):
            return False
        raise BoardError(f"{key}: ожидается true/false, получено {v!r}")

    if k in PIN_FIELDS:
        b.pins[k] = value.upper()
    elif k in ("hall_left", "hall_right"):
        pins = [p.strip().upper() for p in value.replace(" ", ",").split(",") if p.strip()]
        setattr(b, k, pins)
    elif k in FEATURES:
        b.features[k] = boolean(value)
    elif k in ("calib_voltage", "bat_voltage"):
        b.bat_voltage = float(value)
    elif k in ("calib_adc", "bat_adc"):
        b.bat_adc = int(value)
    elif k in ("invert_left", "invert_right"):
        setattr(b, k, boolean(value))
    elif k in ("title", "mcu", "notes"):
        setattr(b, k, value)
    else:
        raise BoardError(f"неизвестный параметр {key}; есть: {', '.join([*PIN_FIELDS, 'hall_left', 'hall_right', *FEATURES, 'calib_voltage', 'calib_adc', 'invert_left', 'invert_right', 'title', 'mcu', 'notes'])}")
    b.validate()


# ----------------------------------------------------------------------------- генерация

def _pin(prefix: str, p: str) -> str:
    m = PIN_RE.match(p)
    return f"#define {prefix}_PIN GPIO_PIN_{int(m.group(2))}\n#define {prefix}_PORT GPIO{m.group(1)}\n"


def header(b: Board) -> str:
    b.validate()
    h = [f"// Generated by hoverflash from boards/{b.name}.toml — do not edit, edit the board file instead.",
         f"// {b.title}", "#ifndef BOARD_CUSTOM_H", "#define BOARD_CUSTOM_H", ""]
    for i, c in enumerate("UVW"):
        h.append(_pin(f"LEFT_HALL_{c}", b.hall_left[i]))
    for i, c in enumerate("UVW"):
        h.append(_pin(f"RIGHT_HALL_{c}", b.hall_right[i]))
    h.append(STD_TIMERS)
    h.append(_pin("LEFT_DC_CUR", b.pins["dc_left"]))
    h.append(_pin("RIGHT_DC_CUR", b.pins["dc_right"]))
    h.append(_pin("DCLINK", b.pins["vbat"]))
    h.append(_pin("LED", b.pins["led"]))
    h.append(_pin("BUZZER", b.pins["buzzer"]))
    h.append(_pin("OFF", b.pins["latch"]))
    h.append(_pin("BUTTON", b.pins["button"]))
    h.append(_pin("CHARGER", b.pins["charger"]))
    h.append(f"#define ADC_CH_DCR              ADC_CHANNEL_{ADC_CHANNEL[b.pins['dc_right']]}")
    h.append(f"#define ADC_CH_DCL              ADC_CHANNEL_{ADC_CHANNEL[b.pins['dc_left']]}")
    h.append(f"#define ADC_CH_VBAT             ADC_CHANNEL_{ADC_CHANNEL[b.pins['vbat']]}\n")
    for k, (macro, what) in FEATURES.items():
        if b.features.get(k):
            h.append(f"#define {macro} 1   // {what}")
    h.append("")
    h.append(f"#define BAT_CALIB_REAL_VOLTAGE  {round(b.bat_voltage * 100)}")
    h.append(f"#define BAT_CALIB_ADC           {b.bat_adc}")
    h.append("\n#endif")
    return "\n".join(h) + "\n"


def build_defines(b: Board) -> dict[str, str]:
    """Правки config.h, которые задаёт плата (направление колёс)."""
    sets = {}
    if b.invert_left:
        sets["INVERT_L_DIRECTION"] = ""
    if b.invert_right:
        sets["INVERT_R_DIRECTION"] = ""
    return sets


def apply_hall_search(b: Board, side: int, perm: tuple[int, int, int], swap: bool) -> list[str]:
    """Записать найденный перебором порядок Холлов. side 0 — левый мост, 1 — правый.

    Повторяет логику прошивки (BENCH_CMD): при swap мост берёт тройку другого разъёма;
    порядок perm[i] — индекс в этой тройке для U, V, W. Возвращает описание изменений.
    """
    own, other = (b.hall_left, b.hall_right) if side == 0 else (b.hall_right, b.hall_left)
    src = other if swap else own
    new = [src[perm[0]], src[perm[1]], src[perm[2]]]
    changes = []
    if swap:
        # разъёмы перепутаны: другой мост получает бывшую тройку этого (порядок проверить отдельно)
        if side == 0:
            b.hall_left, b.hall_right = new, list(own)
        else:
            b.hall_right, b.hall_left = new, list(own)
        changes.append("разъёмы Холлов поменяны местами между мостами — второй мотор проверьте отдельно (spin --search)")
    elif side == 0:
        b.hall_left = new
    else:
        b.hall_right = new
    changes.append(f"{'левый' if side == 0 else 'правый'} мост: U, V, W = {', '.join(new)}")
    b.validate()
    return changes
