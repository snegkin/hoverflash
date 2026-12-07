"""Стендовый прогон моторов через отладчик (прошивка профиля bench, FOC с BENCH_CMD).

Весь прогон — один сеанс openocd: Tcl-цикл каждые ~40 мс меняет bench_seq (пульс),
задаёт газ и снимает обороты, ошибки, iq/id и ток звена выбранного мотора. Если пульс
пропал (скрипт упал, адаптер выдернули) — прошивка сама обнуляет газ через 0.3 с.

Автостоп прямо в цикле (решение за ~40 мс, без Python):
  * обороты ~0, а ток большой несколько замеров подряд (удерживается / неверный порядок
    Холлов) — газ в ноль, не дожидаясь конца импульса;
  * обороты выше предела; ошибка мотора в прошивке.
После импульса — диагноз по оборотам и разложению тока на iq (момент) и id (намагничивание).
"""

import math
import statistics
from dataclasses import dataclass

from . import log, ocd
from .chip import Chip
from .diag import find_elf, symbols, elf_matches_flash
from .errors import decode_errcode

A2BIT = 50          # отсчётов АЦП тока на 1 А (A2BIT_CONV в FOC)
IQ_SCALE = 16 * A2BIT   # iq/id контроллера — fixdt(1,16,4) в отсчётах АЦП
# Колёса держат руками: короткие импульсы на малом газе. Прошивка дополнительно
# ограничивает газ BENCH_CMD_MAX (100) и ток I_MOT_MAX (3 А) профиля bench.
MAX_RUN_S = 1.0
MAX_THROTTLE = 100
RAMP_S = 0.3
STALL_AFTER_S = RAMP_S + 0.15   # раньше колесо может ещё трогаться с места
STALL_RPM = 3
STALL_AMP = 0.5                 # |ток| выше этого при стоящем колесе — признак удержания/неверных Холлов
STALL_SAMPLES = 3               # подряд (~120 мс)
NO_CURRENT_AMP = 0.15
PERMS = ["UVW", "UWV", "VUW", "VWU", "WUV", "WVU"]
MOTORS = {"L": (0, 1, "левый"), "R": (1, 2, "правый")}

# коды остановки из Tcl
STOP_TEXT = {"stall": "автостоп: колесо стоит при большом токе",
             "overspeed": "автостоп: превышен предел оборотов",
             "error": "автостоп: ошибка мотора в прошивке"}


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
# дать прошивке включить моторы (нужно: нет ошибок и команды около 0)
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
        r.verdict, r.text = "not_enabled", "мотор не включился (ошибка мотора или ненулевая команда до импульса)"
        return r
    # окно оценки: газ подан, разгон прошёл (а при автостопе — до момента остановки)
    win = [s for s in samples if s.thr != 0 and s.t >= RAMP_S + 0.1]
    if not win:
        win = [s for s in samples if s.thr != 0][-STALL_SAMPLES:]
    if not win:
        r.verdict, r.text = "no_current", "газ не подавался"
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
        r.text = (f"недопустимое состояние Холлов {', '.join(f'{h:03b}' for h in bad_hall)} — линия Холла "
                  "не на том выводе, оборвана или нет питания датчиков; обороты недостоверны")
    elif r.errs and stop != "stall":
        r.verdict = "error"
        r.text = "ошибка мотора: " + "; ".join(d for e in r.errs for d in decode_errcode(e))
    elif (abs(r.rpm) >= 10 or stop == "overspeed") and same_sign >= 0.8 and r.jitter < 0.5 * max(abs(r.rpm), 1):
        r.verdict = "spinning"
        r.text = "крутится ровно" + (" (остановлен по пределу оборотов)" if stop == "overspeed" else "")
    elif moving and (same_sign < 0.8 or r.jitter >= 0.5 * max(abs(r.rpm), 1)):
        r.verdict, r.text = "jerky", "дёргается туда-обратно — неверный порядок Холлов"
    elif r.amp < NO_CURRENT_AMP:
        r.verdict, r.text = "no_current", ("тока почти нет: фазы не подключены, мост не работает "
                                           "или газа мало, чтобы стронуть колесо")
    elif iq * pwm_sign > 0 and abs(iq) >= abs(idd):
        r.verdict, r.text = "held", ("момент есть, вращения нет — удерживается, заклинило "
                                     "или порядок Холлов сдвинут")
    else:
        r.verdict, r.text = "wrong_halls", ("ток есть, но не создаёт момент в нужную сторону — "
                                            "неверный порядок Холлов")
    if stop and stop != "overspeed":
        r.text += f"  [{STOP_TEXT[stop]} на {stop_t:.2f} с]"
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
        err = next((l for l in ocd.last_log().splitlines() if "Error" in l), "нет данных")
        raise ocd.OpenOCDError(f"стендовый прогон не выполнился: {err.strip()}", ocd.last_log())
    stop, stop_t = "", 0.0
    if "STOP" in raw:
        what, t = raw["STOP"].split()
        stop, stop_t = what, int(t) / 1000
    return _diagnose(samples, bool(int(raw.get("EN0", "0"), 0)), stop, stop_t)


def _check_fw(chip: Chip) -> dict:
    elf, meta = find_elf(chip, None)
    if meta.get("profile") != "bench":
        raise SystemExit(f"В плате прошивка профиля '{meta.get('profile')}', а нужна стендовая:\n"
                         f"  hoverflash.py build bench --board {meta.get('board', 'ПЛАТА')} && "
                         f"hoverflash.py flash firmware/bench_{meta.get('board', 'ПЛАТА')}.bin")
    if not elf_matches_flash(elf):
        raise SystemExit("Флеш не совпадает с записанной стендовой прошивкой — перепрошейте.")
    sy = symbols(elf)
    need = ("bench_seq", "bench_throttle", "bench_hall_perm", "bench_motor", "curL_DC",
            "rtU_Left", "rtU_Right", "pwml", "pwmr")
    missing = [k for k in need if k not in sy]
    if missing:
        raise SystemExit(f"в ELF нет символов {missing} — прошивка собрана без BENCH_CMD")
    return sy


def _fmt(r: Result) -> str:
    return f"{r.rpm:6.0f} об/мин ±{r.jitter:<3.0f} {r.amp:4.2f} А — {r.text}"


def spin(chip: Chip, throttle: int, run_s: float, perm: tuple[int, int], swap: int, motor: str,
         rpm_max: int = 60) -> int:
    sy = _check_fw(chip)
    side, _mask, name = MOTORS[motor]
    run_s = min(run_s, MAX_RUN_S)
    log.info(f"Мотор {name}: газ {throttle} (из 1000), {run_s:.1f} с, предел {rpm_max} об/мин; "
             f"порядок Холлов {PERMS[perm[side]]}, разъёмы {'переставлены' if swap else 'как в прошивке'}")
    r = run(sy, motor, throttle, run_s=run_s, perm=perm, swap=swap, rpm_max=rpm_max)
    log.info("   t    газ   pwm  об/мин    iq,А   id,А  звено,А Холл err")
    for s in r.samples:
        log.info(f"  {s.t:4.2f} {s.thr:5d} {s.pwm:5d} {s.rpm:7d} {s.iq:7.2f} {s.id:6.2f} {s.dc:7.2f}  "
                 f"{s.hall:03b}  {s.err}")
    log.info(f"Итог: {_fmt(r)}")
    return 0 if r.verdict == "spinning" else 1


def _score(r: Result) -> float:
    if r.verdict != "spinning":
        return 0.0
    return abs(r.rpm) / (1 + r.amp) / (1 + r.jitter / max(abs(r.rpm), 1))


def search(chip: Chip, throttle: int, run_s: float, motor: str, swaps=(0, 1), rpm_max: int = 60,
           save: bool = False) -> int:
    """Перебор для одного мотора: привязки разъёмов (2 или заданная) × 6 порядков Холлов."""
    sy = _check_fw(chip)
    side, _mask, name = MOTORS[motor]
    run_s = min(run_s, MAX_RUN_S)
    n = 6 * len(swaps)
    log.info(f"Мотор {name}: перебор {len(swaps)} привязк(и) разъёмов × 6 порядков Холлов = {n} импульсов\n"
             f"до {run_s:.1f} с, газ {throttle}; неверные варианты обрываются автостопом.\n"
             f"Ctrl+C — стоп (газ обнулится сам через 0.3 с).\n")
    res = {}
    for swap in swaps:
        for p in range(6):
            r = run(sy, motor, throttle, run_s=run_s, perm=(p, p), swap=swap, rpm_max=rpm_max)
            res[(swap, p)] = r
            log.info(f"  разъёмы {'переставл.' if swap else 'как есть '} {PERMS[p]}: {_fmt(r)}")
    ranked = sorted(res, key=lambda k: -_score(res[k]))
    best = ranked[0]
    if _score(res[best]) <= 0:
        held = [k for k in res if res[k].verdict == "held"]
        log.info("\nНи один вариант не дал ровного вращения.")
        if held:
            log.info("  Есть варианты «удерживается»: возможно, колесо держат или оно упирается — освободите его.")
        if all(res[k].verdict == "no_current" for k in res):
            log.info("  Тока нет ни в одном варианте: проверьте фазы мотора и ЛБП (ограничение тока >= 2 А),\n"
                     "  попробуйте газ побольше (--throttle 100).")
        return 1
    swap, p = best
    perm = [0, 0]
    perm[side] = p
    log.info(f"\nЛучший вариант для мотора {name}: разъёмы {'ПЕРЕСТАВЛЕНЫ' if swap else 'как в прошивке'}, "
             f"порядок {PERMS[p]}.\nПовтор: hoverflash.py spin --motor {motor} --perm {perm[0]} {perm[1]}"
             + (" --swap" if swap else ""))
    second = [k for k in ranked[1:] if _score(res[k]) > 0.7 * _score(res[best])]
    if save and not second:
        from .boardcmd import save_hall_search
        save_hall_search(chip, side, p, bool(swap))
    elif save:
        log.info("  Не сохраняю: есть близкий второй вариант — проверьте оба через spin и запишите вручную\n"
                 "  (hoverflash.py board set ПЛАТА hall_left=... / hall_right=...).")
    if second:
        k = second[0]
        log.info(f"  Близкий второй вариант: {PERMS[k[1]]}{' (разъёмы переставлены)' if k[0] else ''} — "
                 f"проверьте оба через spin, оставьте тот, где меньше ток.")
    return 0
