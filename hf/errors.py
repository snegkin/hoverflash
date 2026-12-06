"""Разбор типичных ошибок openocd / ST-Link / плат гироскутеров.

Каждое правило: регулярное выражение по логу openocd -> (краткое описание, что делать).
Правила основаны на реально встреченных ситуациях при прошивке плат.
"""

import re

RULES = [
    (r"Could not open USB device|access error|LIBUSB_ERROR_ACCESS",
     "Нет доступа к ST-Link по USB.",
     "Установите udev-правила (пакет stlink-tools/openocd) и переподключите адаптер, "
     "либо выполните: sudo udevadm control --reload-rules && sudo udevadm trigger"),
    (r"open failed|No ST-?Link|unable to open .*stlink|Error: no device found",
     "ST-Link не найден.",
     "Проверьте USB-кабель адаптера (lsusb | grep 0483)."),
    (r"stlink_usb_error_check\(\): unknown/unexpected STLINK status code 0x5|examination failed",
     "МК отвечает по SWD (IDCODE читается), но доступ к памяти отклоняется.",
     "1) Плата может быть обесточена: МК слабо запитан от линий SWD — включите плату. "
     "2) Старая/сбойная прошивка ST-Link (у нас так вёл себя клон с V2J28) — обновите адаптер "
     "утилитой ST STSW-LINK007 (команда doctor покажет версию)."),
    (r"init mode failed|unable to connect to the target|Failed to enter SWD mode",
     "МК не отвечает по SWD.",
     "Плата выключена, или неверно подключены SWCLK/SWDIO/GND (попробуйте поменять SWCLK и SWDIO местами). "
     "На платах гироскутера: SWD-разъём сверху вниз обычно 3V3, SWCLK, GND, SWDIO; 3V3 адаптера не подключать."),
    (r"jtag status contains invalid mode value|communication failure",
     "Связь с МК пропала во время работы.",
     "Скорее всего, плата выключилась: МК был сброшен/отпустил самоподхват питания, или нажата кнопка."),
    (r"UNEXPECTED idcode|expected 1 of 1",
     "IDCODE отладочного порта не как у STM32 (GD32/AT32/клон).",
     "Используйте 'set CPUTAPID 0' (скрипт делает это сам)."),
    (r"Cannot identify target as a STM32 family",
     "openocd не знает этот МК (часто AT32F403).",
     "Для AT32 скрипт пишет флеш через регистры, этот драйвер openocd не нужен."),
    (r"Device Security Bit Set|stm32x device protected|flash.*protected",
     "Включена защита флеш-памяти от чтения/записи.",
     "Снимите защиту командой unlock (сотрёт прошивку), затем перезапустите питание платы."),
    (r"error executing cortex_m crc algorithm",
     "Быстрая проверка CRC не сработала (норма для AT32).",
     "Не ошибка: сверка выполняется побайтовым чтением."),
    (r"Target not halted",
     "Команда требует остановленного ядра.",
     "Обычно повторный запуск помогает; если нет — плата выключается сразу после halt."),
    (r"timed out while waiting for target halted",
     "Ядро не остановилось вовремя.",
     "Плата могла выключиться, либо МК в нестандартном состоянии; попробуйте подключение под сбросом (NRST)."),
]


def explain(log_text: str) -> list[tuple[str, str]]:
    """Вернуть список (описание, совет) для всех сработавших правил, без повторов."""
    found = []
    for pattern, what, fix in RULES:
        if re.search(pattern, log_text) and (what, fix) not in found:
            found.append((what, fix))
    return found


# Звуковые сигналы прошивки FOC (main.c, beepCount) — для подсказок пользователю.
FOC_BEEPS = [
    ("1 низкий сигнал, повторяется", "ошибка мотора (z_errCode): датчики Холла не подключены/КЗ или мотор заблокирован"),
    ("2 низких сигнала", "таймаут АЦП: ручки газа/тормоза не подключены или вне диапазона калибровки"),
    ("3 низких сигнала", "таймаут последовательного порта"),
    ("4 низких сигнала", "таймаут PPM/PWM/Nunchuk"),
    ("5 низких сигналов", "перегрев платы (TEMP_WARNING)"),
    ("частый средний сигнал", "батарея: уровень 1 (низкий заряд)"),
    ("редкий средний сигнал", "батарея: уровень 2"),
    ("быстрые высокие сигналы", "движение назад (BEEPS_BACKWARD)"),
]

# Биты z_errCode контроллера FOC.
FOC_ERR_BITS = {
    0x01: "датчики Холла не подключены (все линии в одном состоянии)",
    0x02: "КЗ/недопустимая комбинация датчиков Холла",
    0x04: "мотор не вращается при подаче напряжения (заблокирован или не подключены фазы)",
}


def decode_errcode(code: int) -> list[str]:
    return [txt for bit, txt in FOC_ERR_BITS.items() if code & bit] or (["нет ошибок"] if code == 0 else [f"код {code}"])
