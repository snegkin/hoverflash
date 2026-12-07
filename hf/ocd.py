"""Run openocd with a generated Tcl script and parse the result."""

import os
import re
import subprocess
import tempfile
from pathlib import Path

from . import log, tools
from .errors import explain
from .i18n import _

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
    return "{" + Path(p).as_posix() + "}"


def last_log() -> str:
    return _last_log


_last_log = ""


def run(tcl_body: str, speed_khz: int = 1000, timeout: int = 240, helpers: bool = True) -> dict:
    """Run Tcl in openocd. Lines '@@KEY=VALUE' are returned as a dict."""
    global _last_log
    script = f"adapter speed {speed_khz}\ninit\n{TCL_HELPERS if helpers else ''}\n{tcl_body}\nexit\n"
    with tempfile.NamedTemporaryFile("w", suffix=".tcl", delete=False, encoding="utf-8") as f:
        f.write(script)
        path = f.name
    log.debug("---- openocd tcl ----\n" + script.strip())
    try:
        proc = subprocess.run([tools.which("openocd") or "openocd", *OPENOCD_BASE, "-f", Path(path).as_posix()],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except FileNotFoundError:
        raise OpenOCDError("openocd: " + tools.hint("openocd"))
    except subprocess.TimeoutExpired as e:
        txt = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        raise OpenOCDError(_("openocd did not answer in time"), txt)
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
        raise OpenOCDError(_("no access to the ST-Link"), text)
    if re.search(r"open failed|no device found", text) and "STLINK" not in text:
        raise OpenOCDError(_("ST-Link not found"), text)
    if "init mode failed" in text or "unable to connect to the target" in text:
        raise BoardNotFound(_("the board does not answer over SWD"), text)
    if "ERROR" in out:
        raise OpenOCDError(out["ERROR"], text)
    if proc.returncode != 0 and not out:
        raise OpenOCDError(_("openocd exited with code {code}").format(code=proc.returncode), text)
    return out


def report(e: OpenOCDError) -> None:
    """Print the error and hints from the log."""
    log.error(str(e))
    for what, fix in e.hints():
        log.info(f"  • {what}\n    → {fix}")
    lf = log.logfile()
    if lf:
        log.info(_("Full log: {path}").format(path=lf))
