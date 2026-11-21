"""Training experiments: change one thing for a few weeks and compare fitness with a forecast.

The forecast is the training-response model from the Analysis tab, run day by day from the
experiment's start. It is given the distance you actually ran (so a change in volume is not
mistaken for the effect of the experiment) and holds your moderate and hard minutes at their
level in the eight weeks before the start. Beating it therefore means fitness rose by more
than your distance alone explains.

Experiments are stored in `experiments.json` in the data folder. The evaluation reads only
`analysis.json`, so it updates whenever the study re-runs (after every sync).
"""

from __future__ import annotations

import json
import math
import time
from datetime import date, timedelta
from pathlib import Path

PRE_DAYS = 28          # runs in the four weeks before the start set the starting fitness
INTENSITY_DAYS = 56    # moderate/hard minutes are held at their level over the eight weeks before
JUDGE_DAYS = 28        # the verdict compares the last four weeks of the experiment
MIN_PRE_RUNS = 5


def path(data_dir: Path, demo: bool = False) -> Path:
    return data_dir / ("experiments.demo.json" if demo else "experiments.json")


def load(file: Path) -> list[dict]:
    try:
        items = json.loads(file.read_text(encoding="utf-8"))
        return items if isinstance(items, list) else []
    except (FileNotFoundError, ValueError):
        return []


def save(file: Path, items: list[dict]) -> None:
    tmp = file.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=1), encoding="utf-8")
    tmp.replace(file)


def create(items: list[dict], name: str, change: str, start: str, weeks: int) -> dict:
    name, change = str(name or "").strip()[:80], str(change or "").strip()[:400]
    if not name:
        raise ValueError("Give the experiment a name.")
    start_d = date.fromisoformat(str(start))
    weeks = int(weeks)
    if not 4 <= weeks <= 26:
        raise ValueError("Length must be 4 to 26 weeks.")
    new_id = int(time.time() * 1000)
    while any(e["id"] == new_id for e in items):   # two creates in the same millisecond
        new_id += 1
    exp = {"id": new_id, "name": name, "change": change, "start": start_d.isoformat(),
           "weeks": weeks, "ended": None, "created": date.today().isoformat()}
    items.append(exp)
    return exp


def end(items: list[dict], exp_id: int, on: date | None = None) -> None:
    for e in items:
        if e["id"] == exp_id and not e.get("ended"):
            e["ended"] = max(date.fromisoformat(e["start"]), on or date.today()).isoformat()
            return
    raise KeyError(exp_id)


def delete(items: list[dict], exp_id: int) -> list[dict]:
    left = [e for e in items if e["id"] != exp_id]
    if len(left) == len(items):
        raise KeyError(exp_id)
    return left


# ---------------------------------------------------------------------------
def _mean(xs):
    return sum(xs) / len(xs) if xs else None


def _sd(xs):
    if len(xs) < 2:
        return None
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def _verdict(diff: float, unc: float) -> tuple[str, str]:
    if diff > 1.96 * unc:
        return "beat", "Beat the forecast"
    if diff > unc:
        return "ahead", "Ahead of the forecast, not yet conclusive"
    if diff >= -unc:
        return "level", "In line with the forecast"
    if diff >= -1.96 * unc:
        return "behind", "Behind the forecast, not yet conclusive"
    return "short", "Fell short of the forecast"


def evaluate(exp: dict, A: dict, today: date | None = None) -> dict:
    """Compare measured fitness during an experiment with the model's forecast.

    Fitness values are in the study's internal units (100 x log speed at the reference heart
    rate); `v` values in the output are speeds in m/s in today's sensor terms."""
    today = today or date.today()
    P, R = A["response"]["planner"], A["response"]
    step = P["step_total"]
    to_f = lambda v: math.log(v) * 100.0 - step * 100.0
    to_v = lambda f: math.exp(f / 100.0 + step)
    start = date.fromisoformat(exp["start"])
    planned_end = start + timedelta(days=7 * exp["weeks"] - 1)
    stop = date.fromisoformat(exp["ended"]) if exp.get("ended") else planned_end
    last = min(stop, today)
    runs = sorted((date.fromisoformat(d[:10]), to_f(v), rid) for d, v, rid in A["fitness"]["runs"])

    pre = [f for d, f, _ in runs if start - timedelta(days=PRE_DAYS) <= d < start]
    out = {"start": start.isoformat(), "planned_end": planned_end.isoformat(), "stop": stop.isoformat(),
           "days_elapsed": max(0, (last - start).days + 1), "days_planned": 7 * exp["weeks"],
           "finished": today > stop, "analysis_date": A.get("generated", "")[:10]}
    if len(pre) < MIN_PRE_RUNS:
        out["status"] = "no_baseline"
        out["message"] = (f"Needs at least {MIN_PRE_RUNS} outdoor runs with heart rate in the four weeks before the start "
                          f"to fix a starting point; found {len(pre)}.")
        return out
    f0 = _mean(pre)

    # daily training series
    T = A["training_daily"]
    t0 = date.fromisoformat(T["start"])
    idx = lambda d: (d - t0).days
    km, mod, hard = T["km"], T["mod_h"], T["hard_h"]
    fast = T.get("vfast_min") or [0.0] * len(km)

    def window(series, d_end: date, days: int) -> float | None:
        i1 = idx(d_end) + 1
        i0 = max(0, i1 - days)
        vals = series[i0:min(i1, len(series))]
        return sum(vals) / days * 7.0 if vals else None

    base = {"km": window(km, start - timedelta(days=1), INTENSITY_DAYS),
            "mod_h": window(mod, start - timedelta(days=1), INTENSITY_DAYS),
            "hard_h": window(hard, start - timedelta(days=1), INTENSITY_DAYS),
            "vfast_min": window(fast, start - timedelta(days=1), INTENSITY_DAYS)}
    out["before"] = base
    if out["days_elapsed"] >= 7:
        n_days = out["days_elapsed"]
        out["during"] = {k: window(s, last, n_days) for k, s in
                         (("km", km), ("mod_h", mod), ("hard_h", hard), ("vfast_min", fast))}

    # day-by-day forecast: fitness closes kappa of the gap to equilibrium every block
    rate = 1.0 - (1.0 - P["kappa"]) ** (1.0 / P["block_days"])
    cols, mu, epu = P["cols"], P["mu"], P["eq_per_unit"]
    t_last = t0 + timedelta(days=len(km) - 1)   # the study may be a day or two older than today
    f = f0
    forecast = []
    d = start
    horizon = max(last, start)
    while d <= horizon:
        km4 = window(km, min(d, t_last), 28)
        x = {"km": km4 if km4 is not None else base["km"], "mod_h": base["mod_h"], "hard_h": base["hard_h"]}
        eq = P["intercept"] + sum(epu[j] * (x[c] - mu[j]) for j, c in enumerate(cols))
        f = f + rate * (eq - f)
        forecast.append((d, f))
        d += timedelta(days=1)
    fc = dict(forecast)
    out["forecast"] = [[d.isoformat(), round(to_v(v), 4)] for d, v in forecast]
    out["baseline_v"] = round(to_v(f0), 4)

    during = [(d, f, rid) for d, f, rid in runs if start <= d <= last]
    out["runs"] = [[d.isoformat(), round(to_v(f), 4), rid] for d, f, rid in during]
    if not during:
        out["status"] = "waiting"
        out["message"] = "No runs with usable heart rate since the start yet. The comparison appears after the next sync."
        return out

    judge_from = max(start, last - timedelta(days=JUDGE_DAYS - 1)) if out["days_elapsed"] >= JUDGE_DAYS else start
    judged = [(f - fc[d]) for d, f, _ in during if d >= judge_from and d in fc]
    diff = _mean(judged)
    run_sd = _sd([f for _, f, _ in during]) or _sd(pre) or 4.0
    pre_sd = _sd(pre) or run_sd
    se = math.sqrt(run_sd**2 / len(judged) + pre_sd**2 / len(pre))
    model_err = float(R.get("resid_sd") or 2.0)
    unc = math.sqrt(se**2 + model_err**2)
    key, label = _verdict(diff, unc)
    out.update({
        "status": "final" if out["finished"] else "running",
        "judge_from": judge_from.isoformat(), "n_judged": len(judged), "n_pre": len(pre),
        "diff_pct": round((math.exp(diff / 100.0) - 1) * 100, 2), "unc_pct": round(unc, 2),
        "se_runs_pct": round(se, 2), "model_err_pct": round(model_err, 2),
        "verdict": key, "verdict_label": label,
        "forecast_now_v": round(to_v(fc[max(fc)]), 4),
        "measured_now_v": round(to_v(_mean([f for d, f, _ in during if d >= judge_from])), 4),
    })
    if not out["finished"]:
        days_left = (stop - today).days
        if days_left < 7:
            out["message"] = f"Provisional until the last day ({stop.isoformat()}); the result is final from the day after."
        else:
            out["message"] = (f"Provisional. {days_left / 7:.0f} weeks to go; training changes usually take 8-12 weeks to show "
                              "in fitness, so early readings mostly reflect day-to-day noise.")
    return out
