"""Checks for the weather adjustment, the experiment tracker and the weekly plan.

Run with:  .venv\\Scripts\\python.exe tests\\test_features.py

Everything runs on simulated data with known answers; nothing is sent anywhere
(the weather service is replaced by a stand-in).
"""

from __future__ import annotations

import contextlib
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

from gdash import experiments, phone, plan, strength, weather  # noqa: E402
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


# ---------------------------------------------------------------------------
def test_strength_log_and_interplay() -> None:
    assert strength.e1rm(100, 1) == 100 and abs(strength.e1rm(100, 5) - 116.667) < 0.01 and strength.e1rm(100, 15) is None
    data = {"version": 1, "workouts": []}
    # empty log: templates follow the routine (Tuesday deadlift, otherwise squat)
    assert [e["name"] for e in strength.template(data, 1)][0] == "Deadlift"
    assert [e["name"] for e in strength.template(data, 3)][0] == "Squat"
    for bad in ({"date": "2026-01-06", "exercises": []},
                {"date": "2026-01-06", "exercises": [{"name": "Squat", "sets": [{"weight_kg": 2000, "reps": 5}]}]},
                {"date": "2026-01-06", "exercises": [{"name": "", "sets": [{"weight_kg": 50, "reps": 5}]}]},
                {"date": "2026-01-06", "rpe": 11, "exercises": [{"name": "Squat", "sets": [{"weight_kg": 50, "reps": 5}]}]}):
        try:
            strength.upsert(data, bad)
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass

    # 16 weeks of Tue/Thu/Sat sessions, squat and deadlift rising 1 kg a week, bench flat
    rng = np.random.default_rng(5)
    start = date(2026, 1, 5)                       # a Monday
    quality, run_km, hrv = [], {}, {}
    for k in range(16 * 7):
        d = start + timedelta(days=k)
        wd = d.weekday()
        if wd in (1, 3, 5):
            legs = "Deadlift" if wd == 1 else "Squat"
            base = (140 if legs == "Deadlift" else 110) + k / 7
            strength.upsert(data, {"date": d.isoformat(), "rpe": 7, "duration_min": 60, "exercises": [
                {"name": legs, "sets": [{"weight_kg": base, "reps": 5}] * 3},
                {"name": "Bench press", "sets": [{"weight_kg": 80, "reps": 5}] * 3},
                {"name": "Lat pulldown", "sets": [{"weight_kg": 60, "reps": 10}, {"weight_kg": "", "reps": ""}]},
                {"name": "Ab crunch", "sets": [{"weight_kg": 30, "reps": 15}] * 2}]})
        if wd != 0:
            run_km[d] = 10.0
            prev_lift = (d - timedelta(days=1)).weekday() in (1, 3, 5)
            out_night = (d - timedelta(days=1)).weekday() == 5       # Saturday night out costs extra
            quality.append([d.isoformat(), float((-2.0 if prev_lift else 0.5) - (3.0 if out_night else 0) + rng.normal(0, 0.5)), k])
        hrv[d] = 60.0 - (6.0 if (d - timedelta(days=1)).weekday() in (1, 3, 5) else 0.0)             - (10.0 if (d - timedelta(days=1)).weekday() == 5 else 0.0) + rng.normal(0, 1)
    assert len(data["workouts"]) == 48
    for k in range(16 * 7):                        # nights out are tagged, not assumed
        d = start + timedelta(days=k)
        if d.weekday() == 5:
            strength.set_day(data, {"date": d.isoformat(), "night_out": True})
    strength.set_day(data, {"date": start.isoformat(), "weight_kg": 80})
    with contextlib.suppress(ValueError):
        strength.set_day(data, {"date": start.isoformat(), "weight_kg": 900})
        raise AssertionError("absurd body weight accepted")
    assert data["workouts"][0]["exercises"][2]["sets"] == [{"weight_kg": 60.0, "reps": 10}]   # empty row dropped

    today = start + timedelta(days=16 * 7 - 1)
    S = strength.summarize(data, today, run_quality=quality, health={"hrv": hrv, "rhr": {}}, run_km=run_km)
    lifts = {l["name"]: l for l in S["lifts"]}
    assert lifts["Squat"]["current_kg"] > lifts["Squat"]["eight_weeks_ago_kg"] and abs(lifts["Bench press"]["best_kg"] - 80 * (1 + 5 / 30)) < 1e-6
    assert any(p["exercise"] == "Squat" for p in S["prs"]) and not any(p["exercise"] == "Bench press" for p in S["prs"])
    assert S["consistency"]["this_week"] == 3 and S["consistency"]["weeks_with_3"] == S["consistency"]["full_weeks"] == 15, S["consistency"]
    assert S["templates"][1][0]["name"] == "Deadlift" and S["templates"][1][0]["sets"][0]["weight_kg"] > 150
    run_after = {r["label"]: r for r in S["interplay"]["run_after"]}
    lower = run_after["Day after a squat or deadlift session"]
    none_ = run_after["No lifting the day before"]
    assert abs(lower["mean"] + 2.0) < 0.4 and abs(none_["mean"] - 0.5) < 0.4, (lower, none_)
    night = {r["label"]: r for r in S["interplay"]["hrv"]}
    assert abs(night["Night after any lifting session"]["mean"] - night["Night after a day without lifting"]["mean"] + 6.0) < 1.5, night
    # the Saturday night out is kept apart, so lifting is not blamed for it
    assert abs(run_after["Day after a night out"]["mean"] + 5.0) < 0.5
    assert S["body_weight"]["log"] == [[start.isoformat(), 80.0]] and S["days"][-1]["night_out"] is False
    assert night["Night out"]["mean"] < night["Night after any lifting session"]["mean"] - 8
    # a brand-new log shows counts instead of results
    small = {"version": 1, "workouts": data["workouts"][:2]}
    S2 = strength.summarize(small, start + timedelta(days=4), run_quality=quality, health=None, run_km=run_km)
    assert all("mean" not in r for r in S2["interplay"]["run_after"])
    csv_text = strength.to_csv(data)
    assert csv_text.splitlines()[0].startswith("date,exercise,set,weight_kg,weight_lb") and len(csv_text.splitlines()) > 400
    wid = data["workouts"][0]["id"]
    strength.upsert(data, {"id": wid, "date": data["workouts"][0]["date"], "exercises": [{"name": "Squat", "sets": [{"weight_kg": 50, "reps": 5}]}]})
    assert len(data["workouts"]) == 48 and data["workouts"][0]["exercises"][0]["sets"][0]["weight_kg"] == 50
    strength.delete(data, wid)
    assert len(data["workouts"]) == 47
    print("ok  strength: validation, templates, progress and records, consistency, lifting-running comparisons, CSV, edit/delete")


# ---------------------------------------------------------------------------
def test_per_exercise_units() -> None:
    data = {"workouts": []}
    t = {e["name"]: e["unit"] for e in strength.template(data, 3)}
    assert t["Lat pulldown"] == "kg" and t["Ab crunch"] == "kg" and t["Squat"] is None
    w = strength.upsert(data, {"date": "2026-03-05", "exercises": [
        {"name": "Squat", "unit": "kg", "sets": [{"weight_kg": 60, "reps": 5}]},
        {"name": "Lat pulldown", "unit": "lb", "sets": [{"weight_kg": 40, "reps": 10}]},
        {"name": "Bench press", "unit": "stone", "sets": [{"weight_kg": 50, "reps": 5}]}]})
    assert [e.get("unit") for e in w["exercises"]] == ["kg", "lb", None]
    t = {e["name"]: e["unit"] for e in strength.template(data, 3)}
    assert t["Squat"] == "kg" and t["Lat pulldown"] == "lb"          # the last choice carries forward
    assert strength.lift_units(data)["Ab crunch"] == "kg"
    res = strength.merge(data, [], 0)
    assert res["changes"][0]["exercises"][0]["unit"] == "kg"          # phones get the unit back
    # daily log syncs both ways, newest write wins
    t0 = strength.now_ms()
    res = strength.merge(data, [], res["server_time"], [{"date": "2026-03-07", "night_out": True, "weight_kg": 81.2, "updated_at": t0},
                                                        {"date": "2026-03-08", "weight_kg": 2, "updated_at": t0}])
    assert res["day_changes"][0]["night_out"] and len(res["rejected_days"]) == 1
    res2 = strength.merge(data, [], res["server_time"], [{"date": "2026-03-07", "night_out": False, "updated_at": t0 - 5}])
    assert not res2["day_changes"] and data["days"][0]["night_out"]   # an older edit loses
    strength.set_day(data, {"date": "2026-03-07", "night_out": False, "weight_kg": 81.2})
    res3 = strength.merge(data, [], res2["server_time"])
    assert res3["day_changes"] == [{"date": "2026-03-07", "night_out": False, "weight_kg": 81.2, "updated_at": data["days"][0]["updated_at"]}]
    print("per-exercise units ok")


def test_phone_sync_and_pairing() -> None:
    import json as _json
    import urllib.error
    import urllib.request

    file = Path(TMP) / "strength-sync.json"
    data = strength.load(file)
    pc = strength.upsert(data, {"date": "2026-03-03", "exercises": [{"name": "Deadlift", "sets": [{"weight_kg": 140, "reps": 5}]}]})
    assert pc["uuid"] and pc["updated_at"] == pc["server_at"]
    first = strength.merge(data, [], 0)                       # a new phone pulls everything
    assert [c["uuid"] for c in first["changes"]] == [pc["uuid"]] and "id" not in first["changes"][0]
    cursor = first["server_time"]
    t = strength.now_ms()
    new = {"uuid": "phone-1", "updated_at": t, "date": "2026-03-05",
           "exercises": [{"name": "Squat", "sets": [{"weight_kg": 110, "reps": 5}] * 3}], "rpe": 8, "duration_min": 50, "notes": ""}
    stale = {**pc, "updated_at": pc["updated_at"] - 1, "exercises": [{"name": "Deadlift", "sets": [{"weight_kg": 1, "reps": 1}]}]}
    bad = {"uuid": "phone-2", "updated_at": t, "date": "2026-03-06", "exercises": []}
    res = strength.merge(data, [new, stale, bad], cursor)
    assert len(data["workouts"]) == 2 and data["workouts"][0]["exercises"][0]["sets"][0]["weight_kg"] == 140   # stale edit ignored
    assert [r["uuid"] for r in res["rejected"]] == ["phone-2"], res["rejected"]
    assert {c["uuid"] for c in res["changes"]} == {"phone-1"}, res["changes"]   # the phone's own write is echoed with the new cursor
    cursor = res["server_time"]
    # dashboard deletes the phone's workout; the phone learns about it on its next sync
    strength.delete(data, next(w["id"] for w in data["workouts"] if w["uuid"] == "phone-1"))
    res = strength.merge(data, [], cursor)
    assert res["changes"] == [{"uuid": "phone-1", "updated_at": res["changes"][0]["updated_at"], "deleted": True}], res
    # phone deletes the PC workout with a newer timestamp
    res = strength.merge(data, [{"uuid": pc["uuid"], "updated_at": strength.now_ms() + 5, "deleted": True}], res["server_time"])
    assert data["workouts"] == [] and {t_["uuid"] for t_ in data["deleted"]} == {"phone-1", pc["uuid"]}
    strength.save(file, data)
    assert strength.load(file)["deleted"]

    # pairing: hashes only, ten-guess limit, removal
    pairing = phone.Pairing(Path(TMP))
    try:
        pairing.pair("ABCD-EFGH", "Pixel")
        raise AssertionError("paired without a code")
    except PermissionError:
        pass
    code = pairing.new_code()["code"]
    try:
        pairing.pair("WRONG-CODE", "Pixel")
        raise AssertionError("accepted a wrong code")
    except PermissionError:
        pass
    token = pairing.pair(code.lower().replace("-", " "), "Pixel 8")
    assert len(token) >= 40 and token not in (Path(TMP) / "phone.json").read_text()
    assert pairing.check(token)["name"] == "Pixel 8" and pairing.check("nope") is None
    assert pairing.code_info() is None                        # one use only

    # the network listener, on a free port, without announcing it on the real network
    store = {"data": strength.load(Path(TMP) / "strength-lan.json")}

    def sync(body):
        out = strength.merge(store["data"], body.get("changes") or [], int(body.get("since") or 0))
        return out
    svc = phone.PhoneService(pairing, sync, port=0)
    svc._announce = lambda: None
    assert svc.start()
    base = f"http://127.0.0.1:{svc.httpd.server_address[1]}"

    def call(path, body=None, token_=None):
        req = urllib.request.Request(base + path, data=None if body is None else _json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token_}"} if token_ else {})})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, _json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, _json.loads(e.read())
    try:
        assert call("/phone/hello")[1]["app"] == "gdash"
        assert call("/phone/sync", {"since": 0, "changes": []})[0] == 401
        assert call("/phone/sync", {"since": 0, "changes": []}, "forged")[0] == 401
        assert call("/api/dashboard")[0] == 404                # nothing else is exposed
        status, body = call("/phone/sync", {"since": 0, "changes": [new]}, token)
        assert status == 200 and body["changes"][0]["uuid"] == "phone-1", body
        pairing.remove(pairing.devices()[0]["id"])
        assert call("/phone/sync", {"since": 0, "changes": []}, token)[0] == 401     # removed devices lose access
    finally:
        svc.stop()
    print("ok  phone sync: two-way merge with last-write-wins and deletions; pairing codes and keys; LAN listener exposes only its routes")


if __name__ == "__main__":
    test_weather_places_and_lookup()
    test_fitness_recovers_heat_effect()
    test_experiment_evaluation()
    test_weekly_plan()
    test_strength_log_and_interplay()
    test_per_exercise_units()
    test_phone_sync_and_pairing()
    print("all checks passed")
