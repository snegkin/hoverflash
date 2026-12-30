"""MCU detection, backup, read protection removal, flash write and verification."""

import hashlib
import json
import tempfile
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import log, ocd
from .i18n import _

FLASH_BASE = 0x08000000

STM32F1_DEVIDS = {
    0x412: "low-density", 0x410: "medium-density", 0x414: "high-density",
    0x430: "XL-density", 0x418: "connectivity line",
}


@dataclass
class Chip:
    family: str          # "stm32f1" | "gd32f1" | "gd32f130" | "at32f403" | "unknown"
    name: str
    core: str
    dbgmcu: int
    flash_kb: int | None
    rdp: bool | None     # True = read protection is on
    uid: str | None
    vendor: str
    stlink: str | None

    @property
    def board_variant(self) -> int:
        """FOC BOARD_VARIANT for the boards we know."""
        return 2 if self.family == "at32f403" else 0

    @property
    def foc(self) -> bool:
        """FOC firmware runs on it (GD32F130 split boards take Gen2.x)."""
        return self.family in ("stm32f1", "gd32f1", "at32f403")

    def describe(self) -> str:
        fl = _("{kb} KB").format(kb=self.flash_kb) if self.flash_kb else _("unknown")
        rdp = {True: _("ON"), False: _("off"), None: _("unknown")}[self.rdp]
        return _("ST-Link:     {stlink}\n"
                 "MCU:         {name}\n"
                 "Core:        {core}\n"
                 "Vendor:      {vendor} (from the debug ROM table)\n"
                 "DBGMCU ID:   0x{dbgmcu:08x}\n"
                 "Flash:       {flash}\n"
                 "Read prot.:  {rdp}\n"
                 "UID:         {uid}\n").format(
            stlink=self.stlink or "?", name=self.name, core=self.core, vendor=self.vendor, dbgmcu=self.dbgmcu,
            flash=fl, rdp=rdp, uid=self.uid or "—") + (
            _("FOC variant: BOARD_VARIANT={variant}").format(variant=self.board_variant) if self.foc
            else _("Firmware:    Gen2.x (split boards, one per motor)"))


def probe() -> Chip:
    r = ocd.run(r"""
try32 CPUID 0xE000ED00
try32 DBGMCU 0xE0042000
try32 FSIZE 0x1FFFF7E0
try32 OBR 0x4002201C
try32 UID0 0x1FFFF7E8
try32 UID1 0x1FFFF7EC
try32 UID2 0x1FFFF7F0
try32 F1X0_UID0 0x1FFFF7AC
try32 F1X0_UID1 0x1FFFF7B0
try32 F1X0_UID2 0x1FFFF7B4
try32 F1X0_GPIOA 0x48000000
try32 PID4 0xE00FFFD0
try32 PID1 0xE00FFFE4
try32 PID2 0xE00FFFE8
""")

    def val(k):
        v = r.get(k, "ERR")
        return None if v == "ERR" else int(v, 16)

    cpuid = val("CPUID")
    if cpuid is None:
        raise ocd.OpenOCDError(_("could not read the core registers"), ocd.last_log())
    part = (cpuid >> 4) & 0xFFF
    core = {0xC23: "Cortex-M3", 0xC24: "Cortex-M4", 0xC20: "Cortex-M0"}.get(part, f"part 0x{part:03x}")
    dbg = val("DBGMCU") or 0

    pid1, pid2, pid4 = val("PID1"), val("PID2"), val("PID4")
    vendor = _("unknown")
    if None not in (pid1, pid2, pid4):
        jep = ((pid1 >> 4) & 0xF) | ((pid2 & 0x7) << 4)
        cont = pid4 & 0xF
        vendor = {(0, 0x20): "STMicroelectronics", (7, 0x51): "GigaDevice", (4, 0x3b): "Artery"}.get(
            (cont, jep), f"JEP106 {cont}:0x{jep:02x}")

    fsize = val("FSIZE")
    flash_kb = (fsize & 0xFFFF) if fsize not in (None, 0xFFFFFFFF) else None
    obr = val("OBR")
    rdp = None if obr is None else bool(obr & 0x2)
    uids = [val(k) for k in ("UID0", "UID1", "UID2")]
    uid = None if None in uids else "".join(f"{u:08x}" for u in uids)

    # GD32F1x0 reports the same DBG ID as GD32F103 (0x13030410); it has the GPIOs on AHB at 0x48000000
    # (a bus error on F103: nothing there) and the UID at 0x1FFFF7AC.
    f1x0 = (core == "Cortex-M3" and vendor == "GigaDevice" and val("F1X0_GPIOA") not in (None, 0)
            and val("UID0") in (None, 0xFFFFFFFF))
    if f1x0:
        uids = [val(k) for k in ("F1X0_UID0", "F1X0_UID1", "F1X0_UID2")]
        uid = None if None in uids else "".join(f"{u:08x}" for u in uids)

    if f1x0:
        family, name = "gd32f130", "GD32F130/150 (GD32F1x0)"
    elif (dbg & 0xFFFF0000) == 0x70050000 and core == "Cortex-M4":
        family, name = "at32f403", f"Artery AT32F403 (PID 0x{dbg:08x})"
    elif core == "Cortex-M3" and (dbg & 0xFFF) in STM32F1_DEVIDS:
        dens = STM32F1_DEVIDS[dbg & 0xFFF]
        if vendor == "GigaDevice":
            family, name = "gd32f1", f"GD32F103 ({dens})"
        else:
            family, name = "stm32f1", _("STM32F103 ({density}) or compatible").format(density=dens)
    else:
        family, name = "unknown", _("unknown MCU")
    if rdp and flash_kb is None and family in ("stm32f1", "gd32f1") and (dbg & 0xFFF) == 0x414:
        flash_kb = 256  # not readable under protection; hoverboard boards use RCT6, 256 KB
    return Chip(family, name, core, dbg, flash_kb, rdp, uid, vendor, r.get("_STLINK"))


def probe_wait(wait_s: float) -> Chip:
    deadline = time.time() + wait_s
    announced = False
    while True:
        try:
            return probe()
        except ocd.BoardNotFound:
            if time.time() >= deadline:
                raise
            if not announced:
                log.info(_("Waiting for the board (up to {sec} s): power it on with a short button press...").format(sec=int(wait_s)))
                announced = True
            time.sleep(0.5)


def dump(path: Path, size: int) -> None:
    ocd.run(f"safe_halt\ndump_image {ocd.tcl_path(path)} 0x{FLASH_BASE:08x} 0x{size:x}\nresume\necho @@OK=1\n",
            timeout=600)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def backup(chip: Chip, out: Path | None, backup_dir: Path) -> Path:
    if chip.rdp:
        raise SystemExit(_("Read protection is on — the firmware cannot be read."))
    if not chip.flash_kb:
        raise SystemExit(_("Flash size unknown."))
    size = chip.flash_kb * 1024
    prefix = f"{chip.family}_{chip.uid or 'nouid'}_"
    if out is None:
        out = backup_dir / f"{prefix}{time.strftime('%Y%m%d-%H%M%S')}.bin"
    if out.exists():
        raise SystemExit(_("File already exists: {path}").format(path=out))
    with tempfile.TemporaryDirectory() as td:
        a, b = Path(td) / "a.bin", Path(td) / "b.bin"
        log.info(_("Reading the flash ({kb} KB), first pass...").format(kb=chip.flash_kb))
        dump(a, size)
        log.info(_("Second pass..."))
        dump(b, size)
        data = a.read_bytes()
        if data != b.read_bytes():
            raise SystemExit(_("The two reads differ — connection problems, backup not saved."))
        # the same copy of this board already exists — no duplicates
        digest = hashlib.sha256(data).hexdigest()
        for old in sorted(backup_dir.glob(f"{prefix}*.bin")) if backup_dir.exists() else []:
            if sha256(old) == digest:
                log.info(_("This backup already exists: {path}").format(path=old))
                return old
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
    used = len(out.read_bytes().rstrip(b"\xff"))
    log.info(_("Saved: {path}\n  sha256 {sha}\n  last non-empty byte at ~{kb} KB").format(path=out, sha=sha256(out), kb=used // 1024))
    return out


def verify(fw: Path) -> bool:
    data = fw.read_bytes()
    with tempfile.TemporaryDirectory() as td:
        rb = Path(td) / "rb.bin"
        dump(rb, len(data))
        got = rb.read_bytes()
    if got == data:
        log.info(_("Verify: match"))
        return True
    first = next(i for i in range(len(data)) if got[i] != data[i])
    log.error(_("Verify: MISMATCH (first difference at 0x{addr:08x})").format(addr=FLASH_BASE + first))
    return False


AT32_FLASH_TCL = r"""
set KEYR 0x40022004
set STS  0x4002200C
set CTRL 0x40022010
proc wait_bsy {} {
  global STS
  for {set i 0} {$i < 2000} {incr i} {
    if {([r32 $STS] & 1) == 0} { return }
    sleep 5
  }
  echo "@@ERROR=FLASH BSY timeout"; exit
}
halt_quiet
mww $KEYR 0x45670123
mww $KEYR 0xCDEF89AB
if {[r32 $CTRL] & 0x80} { echo "@@ERROR=could not unlock FPEC"; exit }
mww $STS 0x34
mww $CTRL 0x04
mww $CTRL 0x44
wait_bsy
mww $CTRL 0x00
if {[r32 0x08000000] != 0xffffffff} { echo "@@ERROR=flash not erased"; exit }
echo "@@ERASED=1"
mww $STS 0x34
mww $CTRL 0x01
load_image FWFILE 0x08000000 bin
wait_bsy
set s [r32 $STS]
mww $CTRL 0x80
if {$s & 0x14} { echo [format "@@ERROR=write error, STS=0x%08x" $s]; exit }
echo "@@WRITTEN=1"
"""

# GD32F1x0: the FMC has the STM32F1 FPEC registers and bits, so the AT32 script (mass erase + programming
# through the debugger) fits as is; GD32F1x0 also takes 32-bit word programming. The watchdogs are frozen
# while halted (DBG_CTL0 FWDGT_HOLD/WWDGT_HOLD) in case the stock firmware runs one.
GD32F1X0_FLASH_TCL = "catch { mww 0xE0042004 [expr {[r32 0xE0042004] | 0x300}] }\n" + AT32_FLASH_TCL

# GD32F1x0 read protection off. Not `stm32f1x unlock`: openocd takes the user option bits from OBR in the
# STM32F1 layout (bits 2..9), on GD32F1x0 they sit in OBSTAT bits 8..15 - it would write garbage into USER
# (e.g. the hardware watchdog bit). Here: erase the option bytes, write SPC = 0xA5 (no protection) and
# USER = 0xFF (defaults: software watchdog, no reset on sleep/standby, BOOT1 off), DATA/WP stay erased
# (= no write protection). Leaving protection mass-erases the main flash; it takes effect after a power cycle.
OB_WRITE_CODE = ("0x4a074806 0x800121a5 0x07db6813 0x21ffd1fc 0x68138041 0xd1fc07db 0xbf00be00 "
                 "0x1ffff800 0x4002200c")    # Thumb, assembled from the routine described in the script

GD32F1X0_UNLOCK_TCL = r"""
set KEY   0x40022004
set OBKEY 0x40022008
set STAT  0x4002200C
set CTL   0x40022010
proc wait_busy {} {
  global STAT
  for {set i 0} {$i < 2000} {incr i} {
    if {([r32 $STAT] & 1) == 0} { return }
    sleep 5
  }
  echo "@@ERROR=FMC busy timeout"; exit
}
catch { mww 0xE0042004 [expr {[r32 0xE0042004] | 0x300}] }
halt_quiet
mww $KEY 0x45670123
mww $KEY 0xCDEF89AB
if {[r32 $CTL] & 0x80} { echo "@@ERROR=could not unlock the FMC"; exit }
mww $OBKEY 0x45670123
mww $OBKEY 0xCDEF89AB
if {([r32 $CTL] & 0x200) == 0} { echo "@@ERROR=could not unlock the option bytes"; exit }
mww $STAT 0x34
mww $CTL 0x220
mww $CTL 0x260
wait_busy
mww $CTL 0x200
echo "@@OBERASED=1"
mww $STAT 0x34
mww $CTL 0x210
# The option bytes are written by a routine run on the MCU (OB_WRITE_CODE, from SRAM), not by debugger
# writes: SPC = 0xA5 starts the mass erase of the main flash, the bus stalls and a debugger write fails
# halfway - on TT-SD2.2 the data arrived corrupted (SPC = 0x03 instead of 0xA5; 0xCC would lock the MCU
# for good). The core simply waits out the stall. Routine: strh 0xA5 -> 0x1FFFF800, wait BUSY,
# strh 0xFF -> 0x1FFFF802, wait BUSY, bkpt.
set code {OB_WRITE_CODE}
for {set i 0} {$i < [llength $code]} {incr i} { mww [expr {0x20000000 + 4 * $i}] [lindex $code $i] }
reg msp 0x20001000
reg xpsr 0x01000000
reg pc 0x20000000
resume
if {[catch {wait_halt 15000}]} { halt; echo "@@ERROR=option byte routine did not finish"; mww $CTL 0x80; exit }
set pc [reg pc]
wait_busy
set s [r32 $STAT]
mww $CTL 0x80
set ob [r32 0x1FFFF800]
echo "@@PC=$pc"
echo [format "@@OB=0x%08x" $ob]
if {$s & 0x14} { echo [format "@@ERROR=option byte write error, STAT=0x%08x" $s]; exit }
if {$ob != 0x00FF5AA5} { echo [format "@@ERROR=option bytes read back as 0x%08x, expected 0x00ff5aa5" $ob]; exit }
echo "@@OK=1"
"""

STM32_FLASH_TCL = r"""
halt_quiet
flash probe 0
flash write_image erase FWFILE 0x08000000 bin
echo "@@WRITTEN=1"
"""


def confirm(question: str, assume_yes: bool) -> None:
    if assume_yes:
        return
    ans = input(question + " [y/N] ")
    if ans.strip().lower() not in ("y", "yes", "д", "да"):
        raise SystemExit(_("Cancelled."))


F1_GPIO_IDR = {"A": 0x40010808, "B": 0x40010C08, "C": 0x40011008, "D": 0x40011408}   # STM32F1/GD32F1/AT32F403


def _button_pin(fw: Path) -> str | None:
    """Power button pin of the board this FOC firmware was built for (from its .json), or None."""
    meta = fw.with_suffix(".json")
    try:
        m = json.loads(meta.read_text(encoding="utf-8"))
        if m.get("firmware", "foc") != "foc" or "POWER_KEY" in m.get("set", {}):
            return None                               # Gen2.x pins live in its layout; with a key it is analog
        import tomllib
        pin = tomllib.loads(m.get("board_file", "")).get("pins", {}).get("button")
    except (OSError, ValueError):
        return None
    return pin if pin and pin[:2] in ("PA", "PB", "PC", "PD") else None


def _wait_power_held(fw: Path, timeout: float = 60) -> None:
    """Before a reset that releases the power latch: wait until the power button is held.
    Reads the button pin over SWD when the board is known; else asks for Enter (or waits 10 s without a terminal)."""
    pin = _button_pin(fw)
    if pin:
        addr, bit = F1_GPIO_IDR[pin[1]], int(pin[2:])
        log.info(_("Waiting for the power button ({pin}) to be held, up to {s} s...").format(pin=pin, s=int(timeout)))
        t_end, held = time.monotonic() + timeout, 0
        while time.monotonic() < t_end:
            try:
                v = ocd.run(f"tryN B 0x{addr:08x} 32 1\n", timeout=20).get("B", "ERR")
            except ocd.OpenOCDError:
                v = "ERR"
            held = held + 1 if v != "ERR" and (int(v, 0) >> bit) & 1 else 0
            if held >= 2:                              # pressed on two reads in a row
                log.info(_("The button is held. Keep holding it until \"Done\"."))
                return
            time.sleep(0.3)
        raise SystemExit(_("The power button was not held — the write was not repeated. The flash is erased: "
                           "power the board holding the button and flash again."))
    if sys.stdin.isatty():
        input(_("Hold the power button and press Enter (keep holding it until \"Done\")... "))
    else:
        time.sleep(10)


def flash(chip: Chip, fw: Path, *, assume_yes: bool, make_backup: bool, backup_dir: Path) -> None:
    data = fw.read_bytes()
    if not data:
        raise SystemExit(_("The firmware file is empty."))
    if chip.flash_kb and len(data) > chip.flash_kb * 1024:
        raise SystemExit(_("The firmware is larger than the MCU flash."))
    if chip.family == "unknown":
        raise SystemExit(_("MCU not recognised — flashing cancelled."))
    meta = fw.with_suffix(".json")
    if meta.exists():                    # built by hoverflash: FOC and Gen2.x run on different MCUs
        fwkind = json.loads(meta.read_text(encoding="utf-8")).get("firmware", "foc")
        if (fwkind == "gen2") == chip.foc:
            raise SystemExit(_("{file} is {kind} firmware, it does not fit {mcu}.").format(
                file=fw.name, kind="Gen2.x" if fwkind == "gen2" else "FOC", mcu=chip.name))
    if chip.rdp:
        raise SystemExit(_("Read protection is on. First: hoverflash.py unlock --flash FILE "
                           "(erases the stock firmware). If unlock was already done, the board has not been "
                           "power-cycled yet: unlocking takes effect only after a full power cycle."))
    if make_backup:
        backup(chip, None, backup_dir)
    confirm(_("Write {file} ({size} bytes) to {mcu}?").format(file=fw.name, size=len(data), mcu=chip.name), assume_yes)
    tcl = {"at32f403": AT32_FLASH_TCL, "gd32f130": GD32F1X0_FLASH_TCL}.get(chip.family, STM32_FLASH_TCL)
    tcl = tcl.replace("FWFILE", ocd.tcl_path(fw))
    log.info(_("Erasing and writing (core halted, power held)..."))
    try:
        r = ocd.run(tcl, timeout=600)
        ok = r.get("WRITTEN") == "1"
    except ocd.BoardNotFound:
        raise
    except ocd.OpenOCDError:
        ok = False
    if not ok:
        # The write over the running firmware failed and the flash is (partly) erased: nothing to lose now.
        # Again after a full reset - it releases the power latch, so the button has to hold the power.
        log.warn(_("The write over the running firmware failed; the flash is erased now.\n"
                   "The write is repeated after a reset, and a reset releases the power latch:\n"
                   "PRESS AND HOLD the power button (or keep the key on) until \"Done\"."))
        _wait_power_held(fw)
        r = ocd.run(tcl.replace("halt_quiet", "reset halt"), timeout=600)
        if r.get("WRITTEN") != "1":
            raise ocd.OpenOCDError(_("write not confirmed"), ocd.last_log())
    if not verify(fw):
        raise SystemExit(_("The firmware was written with errors! Write it again."))
    restart(fw)
    log.info(_("Done. The MCU was restarted: on hoverboard boards a reset releases the power latch —\n"
               "if the board turned off, power it on with a short button press."))


def restart(fw: Path | None = None) -> None:
    """Full system reset after a write; if the board stays powered (button held, key, jumper) and the FOC
    firmware is known, check that its main loop runs."""
    try:
        r = ocd.run("restart_mcu\necho @@OK=1\n", timeout=30)
    except ocd.OpenOCDError:
        return                                     # board off: the reset released the power latch
    csr = r.get("RSTCSR", "ERR")
    if csr == "ERR":
        return
    if not int(csr, 16) & (1 << 28):
        log.warn(_("The MCU did not confirm the reset (RCC_CSR={csr}). If the firmware does not run, "
                      "switch the board off and on.").format(csr=csr))
        return
    elf = fw.with_suffix(".elf") if fw else None
    if not elf or not elf.exists():
        return
    try:
        from . import elf as elfmod
        mlc = elfmod.symbols(elf).get("main_loop_counter")
    except Exception:
        return
    if mlc is None:
        return
    time.sleep(1.5)                                # startup: delay, melody, calibration
    try:
        r = ocd.run(f"try32 A 0x{mlc:08x}\nsleep 300\ntry32 B 0x{mlc:08x}\n", timeout=30)
    except ocd.OpenOCDError:
        return
    if "ERR" not in (r.get("A"), r.get("B")) and r.get("A") == r.get("B"):
        log.warn(_("The firmware does not reach its main loop after the reset (the power button is held or\n"
                      "shorted? FOC waits for its release). If the button is released, switch the board off and on."))


def unlock(chip: Chip, *, assume_yes: bool) -> None:
    if chip.family not in ("stm32f1", "gd32f1", "gd32f130"):
        raise SystemExit(_("Unlocking {mcu} is not implemented/tested.").format(mcu=chip.name))
    if chip.rdp is False:
        log.info(_("Protection is already off, nothing to do."))
        return
    confirm(_("Unlocking PERMANENTLY erases the whole flash (the stock firmware). Continue?"), assume_yes)
    if chip.family == "gd32f130":
        r = ocd.run(GD32F1X0_UNLOCK_TCL.replace("OB_WRITE_CODE", OB_WRITE_CODE), timeout=120)
        if r.get("OK") != "1":
            raise ocd.OpenOCDError(_("unlock not confirmed"), ocd.last_log())
        log.debug(f"option bytes: {r.get('OB')}")
    else:
        ocd.run("halt_quiet\nstm32f1x unlock 0\necho @@OK=1\n", timeout=120)
    log.info(_("Protection removed, flash erased. The new settings take effect after a power cycle."))


def wait_power_cycle(timeout_s: float = 300) -> Chip:
    """Wait until the board is unpowered and powered again; return the new MCU state."""
    log.info(_("Fully unpower the board for 2-3 s (disconnect the PSU/battery, not with the button),\n"
               "then power it and HOLD the button: an empty MCU does not hold the power itself."))
    deadline = time.time() + timeout_s
    while time.time() < deadline:            # wait for power loss
        try:
            probe()
            time.sleep(0.5)
        except ocd.BoardNotFound:
            log.info(_("Power lost, waiting for power on..."))
            break
    else:
        raise SystemExit(_("The board was never unpowered."))
    while time.time() < deadline:            # wait for it to come back
        try:
            chip = probe()
            log.info(_("The board is back online."))
            return chip
        except ocd.BoardNotFound:
            time.sleep(0.3)
    raise SystemExit(_("The board did not come back after the power cycle."))
