"""Bench motor runs through the debugger (bench profile firmware, FOC with BENCH_CMD).

A run is one openocd session: a Tcl loop every ~40 ms changes bench_seq (heartbeat),
sets the throttle and reads speed, errors, iq/id and the DC link current of the chosen motor.
If the heartbeat stops (script crashed, adapter unplugged) the firmware zeroes the throttle in 0.3 s.

Autostop right in the loop (decided within ~40 ms, without Python):
  * speed ~0 while the current is high for several samples (held / wrong hall order) —
    throttle to zero without waiting for the end of the pulse;
  * speed above the limit; motor error in the firmware.
After the pulse — a diagnosis from the speed and the current split into iq (torque) and id (flux).
"""

import math
import statistics
from dataclasses import dataclass

from . import log, ocd
from .chip import Chip
from .diag import find_elf, symbols, elf_matches_flash
from .errors import decode_errcode
from .i18n import N_, _

A2BIT = 50          # current ADC counts per 1 A (A2BIT_CONV in FOC)
IQ_SCALE = 16 * A2BIT   # controller iq/id are fixdt(1,16,4) in ADC counts
# Wheels are held by hand: short pulses at low throttle. The firmware also limits
# the throttle to BENCH_CMD_MAX (100) and the current to I_MOT_MAX (3 A) of the bench profile.
MAX_RUN_S = 1.0
MAX_THROTTLE = 100
RAMP_S = 0.3
STALL_AFTER_S = RAMP_S + 0.15   # before that the wheel may still be starting
STALL_RPM = 3
STALL_AMP = 0.5                 # |current| above this with the wheel standing still: held or wrong halls
STALL_SAMPLES = 3               # in a row (~120 ms)
NO_CURRENT_AMP = 0.15
PERMS = ["UVW", "UWV", "VUW", "VWU", "WUV", "WVU"]
MOTORS = {"L": (0, 1, N_("Left motor")), "R": (1, 2, N_("Right motor"))}

# stop codes from Tcl
STOP_TEXT = {"stall": N_("autostop: wheel stands still at high current"),
             "overspeed": N_("autostop: speed limit exceeded"),
             "error": N_("autostop: motor error in the firmware")}


@dataclass
class Sample:
    t: float
    thr: int
    pwm: int
    rpm: int
    err: int
    iq: float
    id: float
    dc: float
    hall: int
    enable: int

    @property
    def amp(self) -> float:
        return math.hypot(self.iq, self.id)


def _s16(v: int) -> int:
    return v - 0x10000 if v & 0x8000 else v


def _tcl(sy: dict, side: int, mask: int, throttle: int, run_s: float, coast_s: float,
         perm: tuple[int, int], swap: int, rpm_max: int) -> str:
    a = {k: f"0x{sy[k]:08x}" for k in ("bench_seq", "bench_throttle", "bench_brake", "bench_hall_perm",
                                       "bench_hall_swap", "bench_motor", "enable")}
    y = sy["rtY_Left" if side == 0 else "rtY_Right"]
    u = sy["rtU_Left" if side == 0 else "rtU_Right"]
    pwm = sy["pwml" if side == 0 else "pwmr"]
    dc = sy["curL_DC" if side == 0 else "curR_DC"]
    stall_raw = int(STALL_AMP * IQ_SCALE)
    return f"""
set seq 0
proc beat {{}} {{ global seq; set seq [expr {{($seq + 1) & 255}}]; mwb {a['bench_seq']} $seq }}
proc s16 {{v}} {{ if {{$v & 0x8000}} {{ return [expr {{$v - 0x10000}}] }}; return $v }}
proc iabs {{v}} {{ if {{$v < 0}} {{ return [expr {{-$v}}] }}; return $v }}
mwh {a['bench_throttle']} 0
mwh {a['bench_brake']} 0
beat
mwb {a['bench_hall_perm']} {perm[0]}
mwb [expr {{{a['bench_hall_perm']} + 1}}] {perm[1]}
mwb {a['bench_hall_swap']} {swap}
mwb {a['bench_motor']} {mask}
# let the firmware enable the motors (needs: no errors and commands near 0)
set t0 [clock milliseconds]
while {{[clock milliseconds] - $t0 < 700}} {{ beat; sleep 40 }}
echo "@@EN0=[read_memory {a['enable']} 8 1]"
set run_ms {int(run_s * 1000)}
set total [expr {{$run_ms + {int(coast_s * 1000)}}}]
set stop ""; set stall 0
set t0 [clock milliseconds]; set i 0
while {{1}} {{
  set el [expr {{[clock milliseconds] - $t0}}]
  if {{$el >= $total}} break
  if {{$el < $run_ms && $stop eq ""}} {{
    set f [expr {{$el / ({RAMP_S} * 1000.0 + 1)}}]
    if {{$f > 1.0}} {{ set f 1.0 }}
    set thr [expr {{int({throttle} * $f)}}]
  }} else {{ set thr 0 }}
  mwh {a['bench_throttle']} [expr {{$thr & 0xFFFF}}]
  beat
  set ym [read_memory 0x{y + 6:08x} 8 1]
  set n  [s16 [read_memory 0x{y + 8:08x} 16 1]]
  set iq [s16 [read_memory 0x{y + 12:08x} 16 1]]
  set id [s16 [read_memory 0x{y + 14:08x} 16 1]]
  set h  [read_memory 0x{u + 4:08x} 8 3]
  set c  [s16 [read_memory 0x{dc:08x} 16 1]]
  set p  [s16 [read_memory 0x{pwm:08x} 16 1]]
  set en [read_memory {a['enable']} 8 1]
  echo "@@S$i=$el $thr $p $n $ym $iq $id $c [expr {{[lindex $h 0]*4 + [lindex $h 1]*2 + [lindex $h 2]}}] $en"
  if {{$thr != 0 && $stop eq ""}} {{
    if {{$ym != 0}} {{ set stop "error" }}
    if {{[iabs $n] > {rpm_max}}} {{ set stop "overspeed" }}
    if {{$el > {int(STALL_AFTER_S * 1000)} && [iabs $n] <= {STALL_RPM} &&
        ([iabs $iq] > {stall_raw} || [iabs $id] > {stall_raw})}} {{ incr stall }} else {{ set stall 0 }}
    if {{$stall >= {STALL_SAMPLES}}} {{ set stop "stall" }}
    if {{$stop ne ""}} {{
      mwh {a['bench_throttle']} 0; beat
      echo "@@STOP=$stop $el"
    }}
  }}
  incr i
  sleep 30
}}
mwh {a['bench_throttle']} 0
beat
"""


@dataclass
class Result:
    samples: list[Sample]
    enabled: bool
    stop: str          # "" | stall | overspeed | error
    stop_t: float
    verdict: str       # spinning | jerky | held | wrong_halls | no_current | error | not_enabled
    text: str
    rpm: float = 0.0
    jitter: float = 0.0
    amp: float = 0.0
    errs: tuple = ()


def _diagnose(samples: list[Sample], enabled: bool, stop: str, stop_t: float) -> Result:
    r = Result(samples, enabled, stop, stop_t, "", "")
    r.errs = tuple(sorted({s.err for s in samples if s.err}))
    if not enabled:
        r.verdict, r.text = "not_enabled", _("the motor was not enabled (motor error or non-zero command before the pulse)")
        return r
    # evaluation window: throttle applied, ramp done (with autostop: up to the stop)
    win = [s for s in samples if s.thr != 0 and s.t >= RAMP_S + 0.1]
    if not win:
        win = [s for s in samples if s.thr != 0][-STALL_SAMPLES:]
    if not win:
        r.verdict, r.text = "no_current", _("no throttle was applied")
        return r
    rpm = [s.rpm for s in win]
    r.rpm, r.jitter = statistics.mean(rpm), statistics.pstdev(rpm)
    r.amp = statistics.mean(s.amp for s in win)
    iq = statistics.mean(s.iq for s in win)
    idd = statistics.mean(s.id for s in win)
    pwm_sign = 1 if statistics.mean(s.pwm for s in win) >= 0 else -1
    moving = [x for x in rpm if abs(x) > STALL_RPM]
    same_sign = max(sum(x > 0 for x in moving), sum(x < 0 for x in moving)) / len(moving) if moving else 0

    bad_hall = sorted({s.hall for s in samples if s.hall in (0, 7)})
    if bad_hall:
        r.verdict = "hall_invalid"
        r.text = _("invalid hall state {states} — a hall line is on the wrong pin, broken or the sensors "
                   "are not powered; the speed is unreliable").format(states=", ".join(f"{h:03b}" for h in bad_hall))
    elif r.errs and stop != "stall":
        r.verdict = "error"
        r.text = _("motor error: ") + "; ".join(d for e in r.errs for d in decode_errcode(e))
    elif (abs(r.rpm) >= 10 or stop == "overspeed") and same_sign >= 0.8 and r.jitter < 0.5 * max(abs(r.rpm), 1):
        r.verdict = "spinning"
        r.text = _("spins smoothly") + (_(" (stopped at the speed limit)") if stop == "overspeed" else "")
    elif moving and (same_sign < 0.8 or r.jitter >= 0.5 * max(abs(r.rpm), 1)):
        r.verdict, r.text = "jerky", _("jerks back and forth — wrong hall order")
    elif r.amp < NO_CURRENT_AMP:
        r.verdict, r.text = "no_current", _("almost no current: phases not connected, the bridge does not work "
                                            "or too little throttle to move the wheel")
    elif iq * pwm_sign > 0 and abs(iq) >= abs(idd):
        r.verdict, r.text = "held", _("torque but no rotation — held, jammed or the hall order is shifted")
    else:
        r.verdict, r.text = "wrong_halls", _("current flows but gives no torque in the right direction — "
                                             "wrong hall order")
    if stop and stop != "overspeed":
        r.text += "  [" + _("{what} at {t:.2f} s").format(what=_(STOP_TEXT[stop]), t=stop_t) + "]"
    return r


def run(sy: dict, motor: str, throttle: int, run_s=MAX_RUN_S, coast_s=0.8, perm=(0, 0), swap=0,
        rpm_max: int = 60) -> Result:
    side, mask, _name = MOTORS[motor]
    run_s, throttle = min(run_s, MAX_RUN_S), max(-MAX_THROTTLE, min(MAX_THROTTLE, throttle))
    raw = ocd.run(_tcl(sy, side, mask, throttle, run_s, coast_s, perm, swap, rpm_max), timeout=60)
    samples = []
    for k, v in raw.items():
        if not k.startswith("S") or not k[1:].isdigit():
            continue
        t, thr, p, n, ym, iq, idd, c, h, en = (int(x, 0) for x in v.split())
        samples.append(Sample(t / 1000, _s16(thr & 0xFFFF), p, n, ym, iq / IQ_SCALE, idd / IQ_SCALE,
                              c / A2BIT, h, en))
    samples.sort(key=lambda s: s.t)
    if not samples:
        err = next((l for l in ocd.last_log().splitlines() if "Error" in l), _("no data"))
        raise ocd.OpenOCDError(_("the bench run failed: {err}").format(err=err.strip()), ocd.last_log())
    stop, stop_t = "", 0.0
    if "STOP" in raw:
        what, t = raw["STOP"].split()
        stop, stop_t = what, int(t) / 1000
    return _diagnose(samples, bool(int(raw.get("EN0", "0"), 0)), stop, stop_t)


def _check_fw(chip: Chip) -> dict:
    elf, meta = find_elf(chip, None)
    if meta.get("profile") != "bench":
        board = meta.get("board", "BOARD")
        raise SystemExit(_("The board runs profile '{profile}' firmware, the bench one is needed:\n"
                           "  hoverflash.py build bench --board {board} && "
                           "hoverflash.py flash firmware/bench_{board}.bin").format(profile=meta.get("profile"), board=board))
    if not elf_matches_flash(elf):
        raise SystemExit(_("The flash does not match the recorded bench firmware — reflash it."))
    sy = symbols(elf)
    need = ("bench_seq", "bench_throttle", "bench_hall_perm", "bench_motor", "curL_DC",
            "rtU_Left", "rtU_Right", "pwml", "pwmr")
    missing = [k for k in need if k not in sy]
    if missing:
        raise SystemExit(_("the ELF has no symbols {names} — the firmware was built without BENCH_CMD").format(names=missing))
    return sy


def _fmt(r: Result) -> str:
    return _("{rpm:6.0f} rpm ±{jitter:<3.0f} {amp:4.2f} A — {text}").format(rpm=r.rpm, jitter=r.jitter, amp=r.amp, text=r.text)


def spin(chip: Chip, throttle: int, run_s: float, perm: tuple[int, int], swap: int, motor: str,
         rpm_max: int = 60) -> int:
    sy = _check_fw(chip)
    side, _mask, name = MOTORS[motor]
    run_s = min(run_s, MAX_RUN_S)
    log.info(_("{motor}: throttle {thr} (of 1000), {t:.1f} s, limit {rpm} rpm; hall order {perm}, {conn}").format(
        motor=_(name), thr=throttle, t=run_s, rpm=rpm_max, perm=PERMS[perm[side]],
        conn=_("connectors swapped") if swap else _("connectors as in the firmware")))
    r = run(sy, motor, throttle, run_s=run_s, perm=perm, swap=swap, rpm_max=rpm_max)
    log.info(_("   t    thr   pwm     rpm    iq,A   id,A   link,A Hall err"))
    for s in r.samples:
        log.info(f"  {s.t:4.2f} {s.thr:5d} {s.pwm:5d} {s.rpm:7d} {s.iq:7.2f} {s.id:6.2f} {s.dc:7.2f}  "
                 f"{s.hall:03b}  {s.err}")
    log.info(_("Result: {text}").format(text=_fmt(r)))
    return 0 if r.verdict == "spinning" else 1


def _score(r: Result) -> float:
    if r.verdict != "spinning":
        return 0.0
    return abs(r.rpm) / (1 + r.amp) / (1 + r.jitter / max(abs(r.rpm), 1))


def search(chip: Chip, throttle: int, run_s: float, motor: str, swaps=(0, 1), rpm_max: int = 60,
           save: bool = False) -> int:
    """Search for one motor: connector assignments (2 or the given one) × 6 hall orders."""
    sy = _check_fw(chip)
    side, _mask, name = MOTORS[motor]
    run_s = min(run_s, MAX_RUN_S)
    n = 6 * len(swaps)
    log.info(_("{motor}: trying {k} connector assignment(s) × 6 hall orders = {n} pulses\n"
               "up to {t:.1f} s, throttle {thr}; wrong variants are cut short by the autostop.\n"
               "Ctrl+C stops (the throttle is zeroed by itself in 0.3 s).\n").format(
        motor=_(name), k=len(swaps), n=n, t=run_s, thr=throttle))
    res = {}
    for swap in swaps:
        for p in range(6):
            r = run(sy, motor, throttle, run_s=run_s, perm=(p, p), swap=swap, rpm_max=rpm_max)
            res[(swap, p)] = r
            log.info(f"  {_('swapped  ') if swap else _('as is    ')} {PERMS[p]}: {_fmt(r)}")
    ranked = sorted(res, key=lambda k: -_score(res[k]))
    best = ranked[0]
    if _score(res[best]) <= 0:
        held = [k for k in res if res[k].verdict == "held"]
        log.info(_("\nNo variant gave smooth rotation."))
        if held:
            log.info(_("  Some variants are \"held\": the wheel may be held or touching something — free it."))
        if all(res[k].verdict == "no_current" for k in res):
            log.info(_("  No current in any variant: check the motor phases and the PSU (current limit >= 2 A),\n"
                       "  try more throttle (--throttle 100)."))
        return 1
    swap, p = best
    perm = [0, 0]
    perm[side] = p
    log.info(_("\nBest variant for {motor}: {conn}, order {perm}.\nRepeat: {cmd}").format(
        motor=_(name), conn=_("connectors SWAPPED") if swap else _("connectors as in the firmware"), perm=PERMS[p],
        cmd=f"hoverflash.py spin --motor {motor} --perm {perm[0]} {perm[1]}" + (" --swap" if swap else "")))
    second = [k for k in ranked[1:] if _score(res[k]) > 0.7 * _score(res[best])]
    if save and not second:
        from .boardcmd import save_hall_search
        save_hall_search(chip, side, p, bool(swap))
    elif save:
        log.info(_("  Not saving: there is a close second variant — check both with spin and store it by hand\n"
                   "  (hoverflash.py board set BOARD hall_left=... / hall_right=...)."))
    if second:
        k = second[0]
        log.info(_("  Close second variant: {perm}{swapped} — check both with spin, keep the one with less current.").format(
            perm=PERMS[k[1]], swapped=_(" (connectors swapped)") if k[0] else ""))
    return 0
