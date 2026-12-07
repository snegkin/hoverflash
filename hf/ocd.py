"""Запуск openocd с генерируемым Tcl-скриптом и разбор результата."""

import os
import re
import subprocess
import tempfile
from pathlib import Path

from . import log
from .errors import explain

OPENOCD_BASE = ["-f", "interface/stlink.cfg", "-c", "set CPUTAPID 0", "-f", "target/stm32f1x.cfg"]

TCL_HELPERS = r"""
proc r32 {a} { return [read_memory $a 32 1] }
# Safe halt: with motors connected a halted core freezes the PWM timers in their current
# state (DC on a winding). Clear MOE on TIM1/TIM8 first - outputs go to the idle (off) state.
proc pwm_off {} {
  foreach bdtr {0x40012C44 0x40013444} {
    catch { mww $bdtr [expr {[read_memory $bdtr 32 1] & ~0x8000}] }
  }
}
proc safe_halt {} { pwm_off; halt }
# For flash writes: a halted core does not stop DMA - running firmware (FOC: ADC->DMA from the
# PWM timer) keeps writing into SRAM, i.e. into openocd's flash-loader buffer, corrupting the
# image in 20-byte chunks. Disable all DMA channels after halt (the MCU is reset afterwards).
proc halt_quiet {} {
  safe_halt
  for {set n 0} {$n < 7} {incr n} { catch { mww [expr {0x40020008 + 20 * $n}] 0 } }
  for {set n 0} {$n < 5} {incr n} { catch { mww [expr {0x40020408 + 20 * $n}] 0 } }
  # ...and interrupts: a pending FOC interrupt taken while openocd's flash algorithm runs
  # ends up in erased flash -> "timeout waiting for algorithm" (seen on an STM32 board).
  catch { mww 0xE000E010 0 }                                         ;# SysTick off
  for {set n 0} {$n < 3} {incr n} {
    catch { mww [expr {0xE000E180 + 4 * $n}] 0xFFFFFFFF }            ;# NVIC ICER: disable
    catch { mww [expr {0xE000E280 + 4 * $n}] 0xFFFFFFFF }            ;# NVIC ICPR: clear pending
  }
  catch { reg primask 1 }
}
proc try32 {key a} {
  if {[catch {set v [read_memory $a 32 1]}]} { echo "@@$key=ERR" } else { echo [format "@@%s=0x%08x" $key $v] }
}
proc tryN {key a w n} {
  if {[catch {set v [read_memory $a $w $n]}]} { echo "@@$key=ERR" } else { echo "@@$key=$v" }
}
"""


class OpenOCDError(Exception):
    def __init__(self, msg: str, log_text: str = ""):
        super().__init__(msg)
        self.log_text = log_text

    def hints(self) -> list[tuple[str, str]]:
        return explain(self.log_text)


class BoardNotFound(OpenOCDError):
    pass


def tcl_path(p: Path) -> str:
    return "{" + str(p) + "}"


def last_log() -> str:
    return _last_log


_last_log = ""


def run(tcl_body: str, speed_khz: int = 1000, timeout: int = 240, helpers: bool = True) -> dict:
    """Выполнить Tcl в openocd. Строки '@@KEY=VALUE' возвращаются словарём."""
    global _last_log
    script = f"adapter speed {speed_khz}\ninit\n{TCL_HELPERS if helpers else ''}\n{tcl_body}\nexit\n"
    with tempfile.NamedTemporaryFile("w", suffix=".tcl", delete=False) as f:
        f.write(script)
        path = f.name
    log.debug("---- openocd tcl ----\n" + script.strip())
    try:
        proc = subprocess.run(["openocd", *OPENOCD_BASE, "-f", path],
                              capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise OpenOCDError("openocd не найден. Установите: sudo apt install openocd")
    except subprocess.TimeoutExpired as e:
        txt = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        raise OpenOCDError("openocd не ответил вовремя", txt)
    finally:
        os.unlink(path)
    text = proc.stdout + proc.stderr
    _last_log = text
    log.debug(f"---- openocd output (rc={proc.returncode}) ----\n" + text.strip())

    out = {}
    for line in text.splitlines():
        m = re.match(r"@@(\w+)=(.*)", line.strip())
        if m:
            out[m.group(1)] = m.group(2).strip()
    m = re.search(r"STLINK (V\d+J\d+\w*)", text)
    if m:
        out.setdefault("_STLINK", m.group(1))

    if re.search(r"Could not open USB device|access error|LIBUSB_ERROR", text):
        raise OpenOCDError("нет доступа к ST-Link", text)
    if re.search(r"open failed|no device found", text) and "STLINK" not in text:
        raise OpenOCDError("ST-Link не найден", text)
    if "init mode failed" in text or "unable to connect to the target" in text:
        raise BoardNotFound("плата не отвечает по SWD", text)
    if "ERROR" in out:
        raise OpenOCDError(out["ERROR"], text)
    if proc.returncode != 0 and not out:
        raise OpenOCDError(f"openocd завершился с кодом {proc.returncode}", text)
    return out


def report(e: OpenOCDError) -> None:
    """Вывести ошибку и подсказки по логу."""
    log.error(str(e))
    for what, fix in e.hints():
        log.info(f"  • {what}\n    → {fix}")
    lf = log.logfile()
    if lf:
        log.info(f"Полный лог: {lf}")
