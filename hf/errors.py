"""Typical openocd / ST-Link / hoverboard mainboard errors explained.

Each rule: a regular expression over the openocd log -> (short description, what to do).
The rules come from situations actually met while flashing boards.
"""

import re

from .i18n import N_, _

RULES = [
    (r"Could not open USB device|access error|LIBUSB_ERROR_ACCESS",
     N_("No USB access to the ST-Link."),
     N_("Linux: install the udev rules and replug the adapter — from the release: "
        "sudo cp tools/xpack-openocd-*/openocd/contrib/60-openocd.rules /etc/udev/rules.d/ && "
        "sudo udevadm control --reload-rules (the openocd package installs them too). "
        "Windows: the ST-Link driver (STSW-LINK009) or WinUSB via Zadig.")),
    (r"open failed|No ST-?Link|unable to open .*stlink|Error: no device found",
     N_("ST-Link not found."),
     N_("Check the adapter USB cable (lsusb | grep 0483).")),
    (r"stlink_usb_error_check\(\): unknown/unexpected STLINK status code 0x5|examination failed",
     N_("The MCU answers over SWD (IDCODE is read), but memory access is refused."),
     N_("1) The board may be unpowered: the MCU is weakly powered from the SWD lines — power the board on. "
        "2) Old/buggy ST-Link firmware (a clone with V2J28 behaved like this) — update the adapter "
        "with ST STSW-LINK007 (the doctor command shows the version).")),
    (r"init mode failed|unable to connect to the target|Failed to enter SWD mode",
     N_("The MCU does not answer over SWD."),
     N_("The board is off, or SWCLK/SWDIO/GND are miswired (try swapping SWCLK and SWDIO). "
        "On hoverboard boards the SWD header top to bottom is usually 3V3, SWCLK, GND, SWDIO; "
        "do not connect the adapter's 3V3.")),
    (r"jtag status contains invalid mode value|communication failure",
     N_("Connection to the MCU was lost while working."),
     N_("Most likely the board turned off: the MCU was reset/released the power latch, or the button was pressed.")),
    (r"UNEXPECTED idcode|expected 1 of 1",
     N_("The debug port IDCODE is not an STM32 one (GD32/AT32/clone)."),
     N_("Use 'set CPUTAPID 0' (the script does it itself).")),
    (r"Cannot identify target as a STM32 family",
     N_("openocd does not know this MCU (often AT32F403)."),
     N_("For AT32 the script writes the flash through registers, this openocd driver is not needed.")),
    (r"Device Security Bit Set|stm32x device protected|flash.*protected",
     N_("Flash read/write protection is on."),
     N_("Remove it with unlock (erases the firmware), then power-cycle the board.")),
    (r"error executing cortex_m crc algorithm",
     N_("Fast CRC check failed (normal for AT32)."),
     N_("Not an error: verification is done by reading back byte by byte.")),
    (r"Target not halted",
     N_("The command needs a halted core."),
     N_("Usually a second run helps; if not, the board turns off right after halt.")),
    (r"timed out while waiting for target halted",
     N_("The core did not halt in time."),
     N_("The board may have turned off, or the MCU is in an unusual state; try connecting under reset (NRST).")),
    (r"timeout waiting for algorithm",
     N_("The flash algorithm did not finish (interrupted by the running firmware)."),
     N_("Run flash again: the script disables DMA and interrupts before writing.")),
]


def explain(log_text: str) -> list[tuple[str, str]]:
    """(description, advice) for every matching rule, without duplicates."""
    found = []
    for pattern, what, fix in RULES:
        item = (_(what), _(fix))
        if re.search(pattern, log_text) and item not in found:
            found.append(item)
    return found


# FOC firmware beeps (main.c, beepCount) — for hints to the user.
FOC_BEEPS = [
    (N_("1 low beep, repeating"), N_("motor error (z_errCode): hall sensors not connected/shorted or motor blocked")),
    (N_("2 low beeps"), N_("ADC timeout: throttle/brake handles not connected or outside the calibrated range")),
    (N_("3 low beeps"), N_("serial port timeout")),
    (N_("4 low beeps"), N_("PPM/PWM/Nunchuk timeout")),
    (N_("5 low beeps"), N_("board overheating (TEMP_WARNING)")),
    (N_("fast medium beep"), N_("battery: level 1 (low charge)")),
    (N_("slow medium beep"), N_("battery: level 2")),
    (N_("fast high beeps"), N_("driving backwards (BEEPS_BACKWARD)")),
]

# z_errCode bits of the FOC controller.
FOC_ERR_BITS = {
    0x01: N_("hall sensors not connected (all lines in the same state)"),
    0x02: N_("short/invalid hall sensor combination"),
    0x04: N_("motor does not turn when voltage is applied (blocked or phases not connected)"),
}


def decode_errcode(code: int) -> list[str]:
    if code == 0:
        return [_("no errors")]
    return [_(txt) for bit, txt in FOC_ERR_BITS.items() if code & bit] or [_("code {code}").format(code=code)]
