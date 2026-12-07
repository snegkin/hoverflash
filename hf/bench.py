"""Стендовый прогон моторов через отладчик (прошивка профиля bench, FOC с BENCH_CMD).

Весь прогон — один сеанс openocd: Tcl-цикл каждые ~50 мс меняет bench_seq (пульс),
задаёт газ и раз в ~100 мс снимает обороты, ошибки и ток звена. Если пульс пропал
(скрипт упал, адаптер выдернули) — прошивка сама обнуляет газ через 0.3 с.
"""

import statistics
from dataclasses import dataclass

from . import log, ocd
from .chip import Chip
from .diag import find_elf, symbols, elf_matches_flash
from .errors import decode_errcode

A2BIT = 50          # отсчётов АЦП тока на 1 А (A2BIT_CONV в FOC)
# Колёса держат руками: короткие импульсы на малом газе. Прошивка дополнительно
# ограничивает газ BENCH_CMD_MAX (100) и ток I_MOT_MAX (3 А) профиля bench.
MAX_RUN_S = 1.0
MAX_THROTTLE = 100
RAMP_S = 0.3
PERMS = ["UVW", "UWV", "VUW", "VWU", "WUV", "WVU"]


@dataclass
class Sample:
    t: float
    thr: int
    err: tuple[int, int]
    rpm: tuple[int, int]
    amp: tuple[float, float]
    enable: int
    pwm: tuple[int, int] = (0, 0)


def _s16(v: int) -> int:
    return v - 0x10000 if v & 0x8000 else v


def _tcl(sy: dict, throttle: int, run_s: float, ramp_s: float, coast_s: float,
         perm: tuple[int, int], swap: int, motor: int) -> str:
    a = {k: f"0x{sy[k]:08x}" for k in ("bench_seq", "bench_throttle", "bench_brake", "bench_hall_perm",
                                       "bench_hall_swap", "bench_motor", "enable", "curL_DC", "curR_DC",
                                       "pwml", "pwmr")}
    yl, yr = sy["rtY_Left"], sy["rtY_Right"]
    return f"""
set seq 0
proc beat {{}} {{ global seq; set seq [expr {{($seq + 1) & 255}}]; mwb {a['bench_seq']} $seq }}
proc s16 {{v}} {{ if {{$v & 0x8000}} {{ return [expr {{$v - 0x10000}}] }}; return $v }}
mwh {a['bench_throttle']} 0
mwh {a['bench_brake']} 0
beat
mwb {a['bench_hall_perm']} {perm[0]}
mwb [expr {{{a['bench_hall_perm']} + 1}}] {perm[1]}
mwb {a['bench_hall_swap']} {swap}
mwb {a['bench_motor']} {motor}
# дать прошивке включить моторы (нужно: нет ошибок и команды около 0)
set t0 [clock milliseconds]
while {{[clock milliseconds] - $t0 < 700}} {{ beat; sleep 40 }}
echo "@@EN0=[read_memory {a['enable']} 8 1]"
set total [expr {{int(({run_s} + {coast_s}) * 1000)}}]
set t0 [clock milliseconds]; set i 0
while {{1}} {{
  set el [expr {{[clock milliseconds] - $t0}}]
  if {{$el >= $total}} break
  if {{$el < {int(run_s * 1000)}}} {{
    set f [expr {{$el / ({ramp_s} * 1000.0 + 1)}}]
    if {{$f > 1.0}} {{ set f 1.0 }}
    set thr [expr {{int({throttle} * $f)}}]
  }} else {{ set thr 0 }}
  mwh {a['bench_throttle']} [expr {{$thr & 0xFFFF}}]
  beat
  if {{$i % 2 == 0}} {{
    set yl [read_memory 0x{yl + 6:08x} 8 1]; set nl [read_memory 0x{yl + 8:08x} 16 1]
    set yr [read_memory 0x{yr + 6:08x} 8 1]; set nr [read_memory 0x{yr + 8:08x} 16 1]
    set cl [read_memory {a['curL_DC']} 16 1]; set cr [read_memory {a['curR_DC']} 16 1]
    set en [read_memory {a['enable']} 8 1]
    set pl [read_memory {a['pwml']} 16 1]; set pr [read_memory {a['pwmr']} 16 1]
    echo "@@S$i=$el $thr $yl $nl $yr $nr $cl $cr $en $pl $pr"
  }}
  incr i
  sleep 40
}}
mwh {a['bench_throttle']} 0
beat
"""


def run(sy: dict, throttle: int, run_s=MAX_RUN_S, ramp_s=RAMP_S, coast_s=1.0, perm=(0, 0), swap=0, motor=3) -> tuple[int, list[Sample]]:
    run_s, throttle = min(run_s, MAX_RUN_S), max(-MAX_THROTTLE, min(MAX_THROTTLE, throttle))
    raw = ocd.run(_tcl(sy, throttle, run_s, ramp_s, coast_s, perm, swap, motor), timeout=60)
    samples = []
    for k, v in raw.items():
        if not k.startswith("S") or not k[1:].isdigit():
            continue
        t, thr, el, nl, er, nr, cl, cr, en, pl, pr = (int(x, 0) for x in v.split())
        samples.append(Sample(t / 1000, _s16(thr) if thr > 0x7fff else thr, (el, er), (_s16(nl), _s16(nr)),
                              (_s16(cl) / A2BIT, _s16(cr) / A2BIT), en, (_s16(pl), _s16(pr))))
    samples.sort(key=lambda s: s.t)
    if not samples:
        err = next((l for l in ocd.last_log().splitlines() if "Error" in l), "нет данных")
        raise ocd.OpenOCDError(f"стендовый прогон не выполнился: {err.strip()}", ocd.last_log())
    return int(raw.get("EN0", "0"), 0), samples


def _check_fw(chip: Chip) -> dict:
    elf, meta = find_elf(chip, None)
    if meta.get("profile") != "bench":
        raise SystemExit(f"В плате прошивка профиля '{meta.get('profile')}', а нужна стендовая:\n"
                         f"  hoverflash.py build bench --board {meta.get('board', 'ПЛАТА')} && "
                         f"hoverflash.py flash firmware/bench_{meta.get('board', 'ПЛАТА')}.bin")
    if not elf_matches_flash(elf):
        raise SystemExit("Флеш не совпадает с записанной стендовой прошивкой — перепрошейте.")
    sy = symbols(elf)
    missing = [k for k in ("bench_seq", "bench_throttle", "bench_hall_perm", "bench_motor", "curL_DC") if k not in sy]
    if missing:
        raise SystemExit(f"в ELF нет символов {missing} — прошивка собрана без BENCH_CMD")
    return sy


def _summary(samples: list[Sample], side: int, run_s: float, ramp_s: float) -> dict:
    steady = [s for s in samples if ramp_s + 0.2 <= s.t < run_s and s.thr != 0]
    errs = sorted({s.err[side] for s in samples if s.err[side]})
    if not steady:
        return {"rpm": 0, "amp": 0.0, "jitter": 0, "errs": errs}
    rpm = [s.rpm[side] for s in steady]
    return {"rpm": statistics.mean(rpm), "jitter": statistics.pstdev(rpm),
            "amp": statistics.mean(abs(s.amp[side]) for s in steady), "errs": errs}


def _fmt(sm: dict) -> str:
    e = ",".join(str(x) for x in sm["errs"]) or "0"
    return f"{sm['rpm']:6.0f} об/мин ±{sm['jitter']:<4.0f} {sm['amp']:4.1f} А  err {e}"


MOTORS = {"L": (0, 1, "левый"), "R": (1, 2, "правый")}


def spin(chip: Chip, throttle: int, run_s: float, perm: tuple[int, int], swap: int, motor: str) -> int:
    sy = _check_fw(chip)
    side, mask, name = MOTORS[motor]
    run_s = min(run_s, MAX_RUN_S)
    log.info(f"Мотор {name}: газ {throttle} (из 1000), {run_s:.1f} с; порядок Холлов {PERMS[perm[side]]}, "
             f"разъёмы {'переставлены' if swap else 'как в прошивке'}")
    en0, samples = run(sy, throttle, run_s=run_s, perm=perm, swap=swap, motor=mask)
    if not en0:
        log.warn("моторы не включились перед импульсом (enable=0): ошибка мотора или ненулевая команда")
    for s in samples:
        log.info(f"  {s.t:4.1f}с газ {s.thr:4d} pwm {s.pwm[side]:5d} | {s.rpm[side]:5d} об/мин {s.amp[side]:5.1f} А "
                 f"err {s.err[side]} | вкл {s.enable}")
    sm = _summary(samples, side, run_s, RAMP_S)
    log.info(f"Итог: {_fmt(sm)}" + "".join(f"\n    {d}" for e in sm["errs"] for d in decode_errcode(e)))
    return 0


def _good(sm: dict) -> float:
    """Ровное вращение без ошибок: много оборотов на ампер, малый разброс."""
    if sm["errs"] or abs(sm["rpm"]) < 10:
        return 0.0
    return abs(sm["rpm"]) / (1 + sm["amp"]) / (1 + sm["jitter"] / max(abs(sm["rpm"]), 1))


def search(chip: Chip, throttle: int, run_s: float, motor: str, swaps=(0, 1)) -> int:
    """Перебор для одного мотора: привязки разъёмов (2 или заданная) × 6 порядков Холлов."""
    sy = _check_fw(chip)
    side, mask, name = MOTORS[motor]
    run_s = min(run_s, MAX_RUN_S)
    n = 6 * len(swaps)
    log.info(f"Мотор {name}: перебор {len(swaps)} привязк(и) разъёмов × 6 порядков Холлов = {n} импульсов\n"
             f"по {run_s:.1f} с, газ {throttle}, пауза ~2 с (всего ~{n * 3.5:.0f} с). Ctrl+C — стоп (газ обнулится сам).\n")
    res = {}
    for swap in swaps:
        for p in range(6):
            perm = (p, p)
            en0, samples = run(sy, throttle, run_s=run_s, perm=perm, swap=swap, motor=mask)
            sm = _summary(samples, side, run_s, RAMP_S)
            res[(swap, p)] = sm
            log.info(f"  разъёмы {'переставл.' if swap else 'как есть '} {PERMS[p]}: {_fmt(sm)}"
                     + ("" if en0 else "  (мотор не включился)"))
    ranked = sorted(res, key=lambda k: -_good(res[k]))
    best = ranked[0]
    if _good(res[best]) <= 0:
        log.info("\nНи один вариант не дал ровного вращения без ошибок. Проверьте фазы, ЛБП (ток >= 1 А)\n"
                 "и попробуйте газ побольше (--throttle 80).")
        return 1
    swap, p = best
    perm = [0, 0]
    perm[side] = p
    log.info(f"\nЛучший вариант для мотора {name}: разъёмы {'ПЕРЕСТАВЛЕНЫ' if swap else 'как в прошивке'}, "
             f"порядок {PERMS[p]}.\nПовтор: hoverflash.py spin --motor {motor} --perm {perm[0]} {perm[1]}"
             + (" --swap" if swap else ""))
    if len(ranked) > 1 and _good(res[ranked[1]]) > 0.7 * _good(res[best]):
        log.info(f"  Близкий второй вариант: {PERMS[ranked[1][1]]}"
                 f"{' (разъёмы переставлены)' if ranked[1][0] else ''} — различить на слух/по току.")
    return 0
