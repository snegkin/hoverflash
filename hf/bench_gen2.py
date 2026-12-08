"""Bench motor runs for Gen2.x split boards (gen2-bench profile: REMOTE_BENCH in the Gen2.x fork).

Same idea as bench.py for FOC: one openocd session per pulse, a Tcl loop every ~40 ms changes bench_seq
(heartbeat), sets bench_speed (pwm of 1000) and reads the hall odometer iOdom (one hall step = 4 deg of the
wheel, 90 per turn), the hall state and the DC link current. Without the heartbeat the firmware stops the
motor in 0.3 s. hall_perm (0..5) picks the hall order: logical A/B/C from the A/B/C pins of the layout.

Autostop in the loop: the wheel has not moved a hall step for STALL_SAMPLES samples after the ramp (held /
wrong hall order / too little pwm) - not by current: the firmware measures the DC link current, at a few %
pwm 10-15x below the winding current and in ~0.2 A steps; speed above the limit.
(OpenOCD's Jim Tcl has no `binary`, floats are decoded in Python.)
"""

import statistics
import struct
from dataclasses import dataclass

from . import log, ocd
from .chip import Chip
from .diag import elf_matches_flash, find_elf, symbols
from .i18n import _

MAX_RUN_S = 1.0
MAX_SPEED = 100            # pwm of 1000; the firmware clamps to BENCH_SPEED_MAX (150)
RAMP_S = 0.3
STALL_AFTER_S = RAMP_S + 0.15
STALL_SAMPLES = 3
STEPS_PER_REV = 90
# logical hall A, B, C taken from the pins HALL_A/B/C of the layout (same table as HALL_PERM_SRC in bldc.c)
PERMS = ["ABC", "ACB", "BAC", "BCA", "CAB", "CBA"]
# layouts of GD32F130 that differ from 2.1.1 only in the hall order -> the hall_perm that equals them
LAYOUT_PERM = {"2.1.1": 0, "2.1.10": 1, "2.1.11": 1, "2.1.16": 5}   # 2.1.11: its PHASE_MATCH branch


def _f32(raw: int) -> float:
    return struct.unpack("<f", struct.pack("<I", raw & 0xFFFFFFFF))[0]


def _s32(v: int) -> int:
    return v - (1 << 32) if v & 0x80000000 else v


@dataclass
class Sample:
    t: float
    cmd: int
    odom: int
    hall: int
    amp: float
    enable: int
    rpm: float = 0.0


@dataclass
class Result:
    samples: list[Sample]
    alive: bool
    stop: str
    stop_t: float
    verdict: str = ""
    text: str = ""
    rpm: float = 0.0
    jitter: float = 0.0
    amp: float = 0.0
    steps: int = 0


def _tcl(sy: dict, perm: int, speed: int, run_s: float, coast_s: float, rpm_max: int) -> str:
    a = {k: f"0x{sy[k]:08x}" for k in ("bench_seq", "bench_speed", "bench_alive", "hall_perm", "iOdom", "hall",
                                       "currentDC", "enable")}
    return f"""
set seq 0
proc beat {{}} {{ global seq; set seq [expr {{($seq + 1) & 255}}]; mwb {a['bench_seq']} $seq }}
proc s32 {{v}} {{ if {{$v & 0x80000000}} {{ return [expr {{$v - 0x100000000}}] }}; return $v }}
proc iabs {{v}} {{ if {{$v < 0}} {{ return [expr {{-$v}}] }}; return $v }}
mwh {a['bench_speed']} 0
mwb {a['hall_perm']} {perm}
set t0 [clock milliseconds]
while {{[clock milliseconds] - $t0 < 500}} {{ beat; sleep 40 }}
echo "@@ALIVE=[read_memory {a['bench_alive']} 8 1]"
set run_ms {int(run_s * 1000)}
set total [expr {{$run_ms + {int(coast_s * 1000)}}}]
set stop ""; set stall 0
set lastod [s32 [read_memory {a['iOdom']} 32 1]]; set lastt 0
set t0 [clock milliseconds]; set i 0
while {{1}} {{
  set el [expr {{[clock milliseconds] - $t0}}]
  if {{$el >= $total}} break
  if {{$el < $run_ms && $stop eq ""}} {{
    set f [expr {{$el / ({RAMP_S} * 1000.0 + 1)}}]
    if {{$f > 1.0}} {{ set f 1.0 }}
    set cmd [expr {{int({speed} * $f)}}]
  }} else {{ set cmd 0 }}
  mwh {a['bench_speed']} [expr {{$cmd & 0xFFFF}}]
  beat
  set od [s32 [read_memory {a['iOdom']} 32 1]]
  set h  [read_memory {a['hall']} 8 1]
  set cr [read_memory {a['currentDC']} 32 1]
  set en [read_memory {a['enable']} 8 1]
  echo "@@S$i=$el $cmd $od $h $cr $en"
  if {{$cmd != 0 && $stop eq ""}} {{
    set dt [expr {{$el - $lastt}}]
    if {{$dt > 0}} {{
      set rpm [expr {{60000.0 * ($od - $lastod) / ({STEPS_PER_REV} * $dt)}}]
      if {{abs($rpm) > {rpm_max}}} {{ set stop "overspeed" }}
    }}
    if {{$el > {int(STALL_AFTER_S * 1000)} && [iabs [expr {{$od - $lastod}}]] < 1}} {{ incr stall }} else {{ set stall 0 }}
    if {{$stall >= {STALL_SAMPLES}}} {{ set stop "stall" }}
    if {{$stop ne ""}} {{
      mwh {a['bench_speed']} 0; beat
      echo "@@STOP=$stop $el"
    }}
  }}
  set lastod $od; set lastt $el
  incr i
  sleep 30
}}
mwh {a['bench_speed']} 0
beat
"""


def _diagnose(r: Result) -> Result:
    if not r.alive:
        r.verdict, r.text = "not_alive", _("the firmware did not see the heartbeat — is gen2-bench running?")
        return r
    s = r.samples
    for prev, cur in zip(s, s[1:]):
        dt = cur.t - prev.t
        cur.rpm = 60.0 * (cur.odom - prev.odom) / (STEPS_PER_REV * dt) if dt > 0 else 0.0
    win = [x for x in s if x.cmd != 0 and x.t >= RAMP_S + 0.1] or [x for x in s if x.cmd != 0][-STALL_SAMPLES:]
    if not win:
        r.verdict, r.text = "no_cmd", _("no throttle was applied")
        return r
    rpm = [x.rpm for x in win]
    r.rpm, r.jitter = statistics.mean(rpm), statistics.pstdev(rpm)
    r.amp = statistics.mean(x.amp for x in win)
    r.steps = s[-1].odom - s[0].odom
    moving = [x for x in rpm if abs(x) > 3]
    same_sign = max(sum(x > 0 for x in moving), sum(x < 0 for x in moving)) / len(moving) if moving else 0
    bad_hall = sorted({x.hall for x in s if x.hall in (0, 7)})
    if bad_hall:
        r.verdict = "hall_invalid"
        r.text = _("invalid hall state {states} — a hall line is broken or the sensors are not powered").format(
            states=", ".join(f"{h:03b}" for h in bad_hall))
    elif not any(x.enable for x in win):
        r.verdict, r.text = "not_enabled", _("the firmware kept the bridge off (enable = 0)")
    elif (abs(r.rpm) >= 10 or r.stop == "overspeed") and same_sign >= 0.8 and r.jitter < 0.5 * max(abs(r.rpm), 1):
        r.verdict = "spinning"
        r.text = _("spins smoothly") + (_(" (stopped at the speed limit)") if r.stop == "overspeed" else "")
    elif moving:
        r.verdict, r.text = "jerky", _("jerks or creeps — wrong hall order")
    elif r.amp < 0.15:
        r.verdict, r.text = "no_current", _("almost no current: phases not connected or too little throttle")
    else:
        r.verdict, r.text = "held", _("current but no rotation — wrong hall order, or the wheel is held")
    if r.stop == "stall":
        r.text += "  [" + _("autostop: the wheel did not move, at {t:.2f} s").format(t=r.stop_t) + "]"
    return r


def run(sy: dict, perm: int, speed: int, run_s=MAX_RUN_S, coast_s=0.6, rpm_max: int = 60) -> Result:
    run_s, speed = min(run_s, MAX_RUN_S), max(-MAX_SPEED, min(MAX_SPEED, speed))
    raw = ocd.run(_tcl(sy, perm, speed, run_s, coast_s, rpm_max), timeout=60)
    samples = []
    for k, v in raw.items():
        if k.startswith("S") and k[1:].isdigit():
            t, cmd, od, h, cr, en = (int(x, 0) for x in v.split())
            samples.append(Sample(t / 1000, cmd, od, h, _f32(cr), en))
    samples.sort(key=lambda x: x.t)
    if not samples:
        err = next((l for l in ocd.last_log().splitlines() if "Error" in l), _("no data"))
        raise ocd.OpenOCDError(_("the bench run failed: {err}").format(err=err.strip()), ocd.last_log())
    stop, stop_t = "", 0.0
    if "STOP" in raw:
        what, t = raw["STOP"].split()
        stop, stop_t = what, int(t) / 1000
    return _diagnose(Result(samples, raw.get("ALIVE", "0").strip() not in ("0", "0x00"), stop, stop_t))


def _check_fw(chip: Chip) -> dict:
    elf, meta = find_elf(chip, None)
    if meta.get("profile") != "gen2-bench":
        board = meta.get("board", "BOARD")
        raise SystemExit(_("The board runs profile '{profile}' firmware, the bench one is needed:\n"
                           "  hoverflash.py build gen2-bench --board {board} && "
                           "hoverflash.py flash firmware/gen2-bench_{board}.bin").format(profile=meta.get("profile"), board=board))
    if not elf_matches_flash(elf):
        raise SystemExit(_("The flash does not match the recorded bench firmware — reflash it."))
    sy = symbols(elf)
    missing = [k for k in ("bench_seq", "bench_speed", "bench_alive", "hall_perm", "iOdom", "hall", "currentDC", "enable")
               if k not in sy]
    if missing:
        raise SystemExit(_("the ELF has no symbols {names} — the firmware was built without REMOTE_BENCH").format(names=missing))
    return sy


def _fmt(r: Result) -> str:
    return _("{rpm:6.0f} rpm ±{jitter:<3.0f} {amp:4.2f} A, {steps:+d} hall steps — {text}").format(
        rpm=r.rpm, jitter=r.jitter, amp=r.amp, steps=r.steps, text=r.text)


def spin(chip: Chip, speed: int, run_s: float, perm: int, rpm_max: int = 60) -> int:
    sy = _check_fw(chip)
    log.info(_("Gen2.x bench: pwm {speed} (of 1000), {t:.1f} s, limit {rpm} rpm; hall order {perm} (hall_perm {n})").format(
        speed=speed, t=min(run_s, MAX_RUN_S), rpm=rpm_max, perm=PERMS[perm], n=perm))
    r = run(sy, perm, speed, run_s=run_s, rpm_max=rpm_max)
    log.info(_("   t    pwm   odom  Hall   A     rpm  en"))
    for x in r.samples:
        log.info(f"  {x.t:4.2f} {x.cmd:5d} {x.odom:6d}  {x.hall:03b} {x.amp:5.2f} {x.rpm:6.0f}  {x.enable}")
    log.info(_("Result: {text}").format(text=_fmt(r)))
    return 0 if r.verdict == "spinning" else 1


def _score(r: Result) -> float:
    return abs(r.rpm) / (1 + r.amp) / (1 + r.jitter / max(abs(r.rpm), 1)) if r.verdict == "spinning" else 0.0


def search(chip: Chip, speed: int, run_s: float, rpm_max: int = 60) -> int:
    sy = _check_fw(chip)
    log.info(_("Gen2.x bench: 6 hall orders = 6 pulses up to {t:.1f} s, pwm {speed}; wrong orders are cut short\n"
               "by the autostop. Ctrl+C stops (the motor stops by itself in 0.3 s).\n").format(t=min(run_s, MAX_RUN_S), speed=speed))
    res = {}
    for p in range(6):
        res[p] = run(sy, p, speed, run_s=run_s, rpm_max=rpm_max)
        log.info(f"  {p} {PERMS[p]}: {_fmt(res[p])}")
    ranked = sorted(res, key=lambda k: -_score(res[k]))
    best = ranked[0]
    if _score(res[best]) <= 0:
        log.info(_("\nNo hall order gave smooth rotation."))
        if all(res[k].verdict == "no_current" for k in res):
            log.info(_("  No current at all: check the motor phases, the PSU current limit (>= 2 A), try --throttle 100."))
        return 1
    layouts = [lay for lay, p in LAYOUT_PERM.items() if p == best]
    log.info(_("\nBest hall order: {perm} (hall_perm {n}){layouts}.\nRepeat: hoverflash.py spin --perm {n}").format(
        perm=PERMS[best], n=best, layouts=_(" = layout {names}").format(names=", ".join(layouts)) if layouts else ""))
    second = [k for k in ranked[1:] if _score(res[k]) > 0.7 * _score(res[best])]
    if second:
        log.info(_("  Close second: {perm} (hall_perm {n}) — check both with spin, keep the one with less current.").format(
            perm=PERMS[second[0]], n=second[0]))
    return 0
