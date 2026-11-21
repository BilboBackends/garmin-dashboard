"""Checks for the weather adjustment, the experiment tracker and the weekly plan.

Run with:  .venv\\Scripts\\python.exe tests\\test_features.py

Everything runs on simulated data with known answers; nothing is sent anywhere
(the weather service is replaced by a stand-in).
"""

from __future__ import annotations

import math
import os
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
TMP = tempfile.mkdtemp(prefix="gdash-test-")
os.environ["GDASH_DATA_DIR"] = TMP

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from gdash import experiments, plan, weather  # noqa: E402
from gdash.lab import fitness  # noqa: E402
from gdash.store import Store  # noqa: E402


# ---------------------------------------------------------------------------
def test_weather_places_and_lookup() -> None:
    rng = np.random.default_rng(1)
    home = [(45.04 + rng.normal(0, 0.03), -93.02 + rng.normal(0, 0.03)) for _ in range(40)]
    away = [(46.83 + rng.normal(0, 0.02), -93.28 + rng.normal(0, 0.02)) for _ in range(25)]
    trips = [(40.7, -74.0), (51.5, -0.1), (35.0, 139.0)]
    found = weather.places(home + away + trips)
    assert len(found) == 2, found
    assert found[0] == (45.0, -93.0) and found[1] == (46.8, -93.3), found   # rounded to 0.1 degree

    # Stand-in for Open-Meteo: temperature = hour of the day, dew point = temperature - 5.
    calls = []

    def fake_get(url, params, timeout, headers):
        calls.append(params)
        start, end = date.fromisoformat(params["start_date"]), date.fromisoformat(params["end_date"])
        hours = int(((end - start).days + 1) * 24)
        times = [(datetime(start.year, start.month, start.day) + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(hours)]

        class R:
            def raise_for_status(self):
                pass

            def json(self):
                return {"hourly": {"time": times, "temperature_2m": [float(i % 24) for i in range(hours)],
                                   "dew_point_2m": [float(i % 24) - 5 for i in range(hours)]}}
        assert "lat" not in str(params.get("hourly")) and set(params) == {
            "latitude", "longitude", "start_date", "end_date", "hourly", "timezone"}, params
        return R()

    starts = {i: p for i, p in enumerate(home + away + trips)}
    original = weather.run_starts
    weather.run_starts = lambda store: starts
    try:
        cache = weather.update(None, date(2026, 1, 1), log=lambda *_: None, today=date(2026, 1, 20), get=fake_get)
        assert len(calls) == 2 and calls[0]["latitude"] == "45.0", calls
        assert len(cache["places"]["45.0,-93.0"]["temp"]) == 20 * 24
        # next day: only the recent tail is fetched again, and the series stays aligned
        cache = weather.update(None, date(2026, 1, 1), log=lambda *_: None, today=date(2026, 1, 21), get=fake_get)
        assert calls[-1]["start_date"] == (date(2026, 1, 20) - timedelta(days=weather.REFRESH_DAYS)).isoformat(), calls[-1]
        assert len(cache["places"]["45.0,-93.0"]["temp"]) == 21 * 24
        assert cache["places"]["45.0,-93.0"]["temp"][24 * 15 + 7] == 7.0
    finally:
        weather.run_starts = original

    runs = [(0, "2026-01-10T06:00:00+00:00", 3600.0),     # home, 06:00-07:00 UTC -> mean temp 6.5
            (50, "2026-01-10T12:00:00+00:00", 1800.0),    # second place, 12:00-12:30 -> 12.25
            (len(home) + len(away), "2026-01-10T06:00:00+00:00", 3600.0)]   # a trip: no weather
    wx = weather.for_runs(cache, starts, runs)
    assert set(wx) == {0, 50}, wx
    assert abs(wx[0]["temp_c"] - 6.5) < 1e-6 and abs(wx[0]["dew_c"] - 1.5) < 1e-6, wx[0]
    assert abs(wx[50]["temp_c"] - 12.25) < 1e-6 and wx[50]["place"] == 1, wx[50]
    print("ok  weather: places found and rounded, incremental fetch, per-run lookup, trips excluded")


# ---------------------------------------------------------------------------
def _simulated_runs(n_days: int = 900, heat_sq: float = -0.03, seed: int = 3) -> pd.DataFrame:
    """Runs whose speed at a fixed heart rate depends only on a slow fitness trend and the weather."""
    rng = np.random.default_rng(seed)
    t0 = pd.Timestamp("2023-01-02 06:00")
    rows = []
    for k in range(n_days):
        if rng.random() < 0.3:
            continue
        start = t0 + pd.Timedelta(days=k, minutes=int(rng.integers(-30, 60)))
        temp = rng.uniform(4, 32)
        dew = temp - rng.uniform(0, 9)
        s = fitness.heat_index_f(temp, dew)
        h = max(s - 100, 0) / 10
        fit_trend = 0.03 * math.sin(k / 150)
        hr_run = rng.normal(150, 6)
        log_v = math.log(2.8) + fit_trend + 0.05 * (hr_run - 150) / 10 + heat_sq * h * h / 10 + rng.normal(0, 0.02)
        segs = [[m, float(math.exp(log_v + rng.normal(0, 0.01))), float(hr_run + rng.normal(0, 2))] for m in (12, 18, 24, 30, 36, 42)]
        rows.append({"id": k, "start": start, "date": start.normalize(), "hour": start.hour + start.minute / 60,
                     "doy": start.day_of_year, "era": "fr955" if k > n_days // 2 else "fr235",
                     "strap_paired": k > n_days * 0.75, "run": True, "treadmill": False, "segs": segs,
                     "temp_c": temp if k % 10 else np.nan, "dew_c": dew if k % 10 else np.nan})
    return pd.DataFrame(rows)


def test_fitness_recovers_heat_effect() -> None:
    runs = _simulated_runs()
    F = fitness.fit(runs, pd.Timestamp("2025-06-30"))
    W = F["weather"]
    assert W is not None and W["n_runs"] > 500, W
    true_150 = (math.exp(-0.03 * 25 / 10) - 1) * 100            # -7.2% at temperature + dew point 150
    assert abs(W["heat_curve"][150] - true_150) < 1.0, (W["heat_curve"][150], true_150)
    assert abs(W["heat_curve"][100]) < 1e-9
    # a step and a bend in the smooth curve are partly interchangeable, so only a loose check here
    assert abs(F["coefs"]["step_fr955"]) < 0.02 and abs(F["coefs"]["step_strap"]) < 0.02, F["coefs"]
    G = fitness.fit(runs, pd.Timestamp("2025-06-30"), weather=False)
    assert G["weather"] is None and G["resid_sd_run_pct"] > F["resid_sd_run_pct"] + 0.5
    print(f"ok  fitness model recovers a known heat effect ({W['heat_curve'][150]:.1f}% vs {true_150:.1f}% at 150)")


# ---------------------------------------------------------------------------
def _analysis(today: date, during_shift_pct: float, n_days: int = 200) -> dict:
    """Minimal analysis.json: steady 50 km weeks, fitness sitting exactly at the model's equilibrium."""
    f_eq = math.log(2.8) * 100
    t0 = today - timedelta(days=n_days - 1)
    exp_start = today - timedelta(days=69)
    runs = []
    rng = np.random.default_rng(0)
    for k in range(n_days):
        d = t0 + timedelta(days=k)
        if k % 7 in (2, 5):
            continue
        f = f_eq + rng.normal(0, 1.0) + (100 * math.log(1 + during_shift_pct / 100) if d >= exp_start + timedelta(days=28) else 0.0)
        runs.append([d.isoformat(), round(math.exp(f / 100), 6), k])
    return {
        "generated": today.isoformat() + "T08:00:00",
        "fitness": {"runs": runs},
        "response": {"resid_sd": 2.0, "planner": {"intercept": f_eq, "mu": [50.0, 1.0, 0.2], "eq_per_unit": [0.1, 1.0, 0.0],
                                                  "cols": ["km", "mod_h", "hard_h"], "kappa": 0.4, "step_total": 0.0, "block_days": 28}},
        "training_daily": {"start": t0.isoformat(), "km": [50 / 7] * n_days, "mod_h": [1 / 7] * n_days,
                           "hard_h": [0.2 / 7] * n_days, "vfast_min": [0.0] * n_days},
    }


def test_experiment_evaluation() -> None:
    today = date(2026, 6, 30)
    items: list[dict] = []
    e = experiments.create(items, "Faster session", "1 x intervals a week", (today - timedelta(days=69)).isoformat(), 10)
    after = today + timedelta(days=1)                         # the day after the last planned day
    flat = experiments.evaluate(e, _analysis(today, 0.0), after)
    assert flat["status"] == "final" and flat["verdict"] == "level", flat
    assert abs(flat["diff_pct"]) < 1.0, flat["diff_pct"]
    assert all(abs(v - 2.8) < 0.03 for _, v in flat["forecast"]), "forecast should stay at equilibrium"
    up = experiments.evaluate(e, _analysis(today, 6.0), after)
    assert up["verdict"] == "beat" and 5.0 < up["diff_pct"] < 7.0, (up["verdict"], up["diff_pct"])
    down = experiments.evaluate(e, _analysis(today, -3.0), after)
    assert down["verdict"] == "behind", (down["verdict"], down["diff_pct"])

    # running experiment, and one with no runs before the start
    mid = experiments.evaluate(e, _analysis(today, 0.0), today - timedelta(days=30))
    assert mid["status"] == "running" and "Provisional" in mid["message"], mid
    late = experiments.create(items, "Too early", "", (today + timedelta(days=300)).isoformat(), 8)
    assert experiments.evaluate(late, _analysis(today, 0.0), today)["status"] == "no_baseline"

    experiments.end(items, e["id"], on=today)
    assert items[0]["ended"] == today.isoformat()
    items = experiments.delete(items, late["id"])
    assert len(items) == 1
    for bad in ({"name": "", "start": "2026-01-01", "weeks": 8}, {"name": "x", "start": "2026-01-01", "weeks": 2}):
        try:
            experiments.create(items, bad["name"], "", bad["start"], bad["weeks"])
            raise AssertionError("accepted invalid experiment")
        except ValueError:
            pass
    print("ok  experiment tracker: level, beat and behind verdicts on known data; running, no-baseline and validation")


# ---------------------------------------------------------------------------
def test_weekly_plan() -> None:
    p = plan.validate({"start": "2026-06-03", "start_km": 50, "goal_km": 70, "ramp_pct": 10, "cutback_every": 4,
                       "cutback_pct": 80, "run_days": 5})
    assert p["start"] == "2026-06-01", p                       # snapped to Monday
    weeks = [plan.planned(p, date(2026, 6, 1) + timedelta(weeks=k)) for k in range(7)]
    assert [w[1] for w in weeks] == ["build", "build", "build", "cutback", "hold", "hold", "hold"], weeks
    assert abs(weeks[1][0] - 55) < 1e-6 and abs(weeks[3][0] - 50 * 1.1**3 * 0.8) < 0.01, weeks
    for bad in ({"start_km": 50, "goal_km": 70, "ramp_pct": 40}, {"start_km": 50, "goal_km": 70, "cutback_every": 1}):
        try:
            plan.validate(bad)
            raise AssertionError("accepted invalid plan")
        except ValueError:
            pass

    store = Store(Path(TMP) / "plan.db")
    aid = 1

    def add_run(day: date, km: float) -> None:
        nonlocal aid
        store.upsert_activity({"id": aid, "start_local": f"{day.isoformat()}T06:05:00", "type": "running", "name": "Run",
                               "distance_m": km * 1000, "duration_s": km * 360, "avg_hr": 145, "max_hr": 160, "summary": "{}"})
        aid += 1
    # three ordinary 40 km weeks, then this week: Mon 10 km, Wed (today) 8 km
    for wk in (1, 2, 3):
        for dd in range(5):
            add_run(date(2026, 6, 29) - timedelta(weeks=wk) + timedelta(days=dd), 8.0)
    add_run(date(2026, 6, 29), 10.0)
    add_run(date(2026, 7, 1), 8.0)
    add_run(date(2026, 7, 1), 0.0)                             # zero-distance entries are ignored
    store.upsert_activity({"id": 999, "start_local": "2026-06-30T17:00:00", "type": "cycling", "name": "Ride",
                           "distance_m": 30000, "duration_s": 3600, "avg_hr": 120, "max_hr": 140, "summary": "{}"})
    p = plan.validate({"start": "2026-06-01", "start_km": 50, "goal_km": 70, "ramp_pct": 10, "run_days": 5})
    S = plan.status(p, store, today=date(2026, 7, 1))
    assert S["capped"] and abs(S["target"] - 44.0) < 1e-6, S            # plan says 66.55, capped at 40 x 1.1
    assert S["done_km"] == 18.0 and S["run_days_done"] == 2 and S["ran_today"], S
    assert S["days_left"] == 4 and S["runs_left"] == 3 and abs(S["per_run_km"] - 26 / 3) < 0.01, S
    assert any("capped" in n["text"] for n in S["notes"]), S["notes"]
    assert len(S["history"]) == 12 and S["history"][-2]["actual"] == 40.0, S["history"][-2:]
    store.close()
    print("ok  weekly plan: build/cutback/hold sequence, capping after real weeks, this-week status")


if __name__ == "__main__":
    test_weather_places_and_lookup()
    test_fitness_recovers_heat_effect()
    test_experiment_evaluation()
    test_weekly_plan()
    print("all checks passed")
