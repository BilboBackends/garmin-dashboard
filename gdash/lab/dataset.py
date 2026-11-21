"""Assemble analysis tables (pandas) from the store: one row per run, one row per day."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from .. import analytics
from ..store import Store
from . import extract

HEALTH_KEYS = ["rhr", "hrv", "sleep_h", "deep_h", "rem_h", "sleep_score", "stress", "bb_high", "bb_low",
               "spo2", "resp", "steps", "sleep_start", "sleep_end"]
LAB_KEYS = ["product", "strap_paired", "vo2", "vo2_b", "vo2_profile", "recovery_min", "load_peak", "peak_met_vo2",
            "weight_kg", "max_hr_setting", "lthr_setting", "thr_power_setting", "rpe", "feel", "sweat_ml",
            "stamina_start", "stamina_end", "stamina_min", "label_code", "record_interval", "median_v",
            "bout_n", "bout_s", "bout_v", "bout_longest_s", "bout_hr_peak", "stride_n", "pace_cv_lab",
            "pc_first", "pc_first_min", "pc_early", "pc_end", "pc_min", "pc_mean", "bb_start", "bb_end",
            "wrist_minus_hr", "wrist_abs_diff", "gct", "vo", "vr", "step_mm", "power", "cadence",
            "hr_p95", "m79_f15", "m79_f38", "m79_f9", "m499_f0", "te_aerobic", "te_anaerobic", "start_utc"]


def load(store: Store, today: date | None = None) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    today = today or date.today()
    acts = analytics.load_activities(store)
    health, _ = analytics.resolve_health(store)
    runs_only = [a for a in acts if a["run"]]
    params = analytics.athlete_params(store, runs_only, health, today)
    analytics.enrich(acts, params)
    lab = extract.load_all(store)

    rows = []
    for a in acts:
        f = dict(lab.get(a["id"], {}))
        f["pace_cv_lab"] = f.pop("pace_cv", None)
        row = {
            "id": a["id"], "start": pd.Timestamp(a["start"]), "date": pd.Timestamp(a["day"]),
            "type": a["type"], "run": a["run"], "treadmill": "treadmill" in a["type"],
            "name": a["name"], "dist_km": a["dist"] / 1000.0, "moving_min": a["moving_s"] / 60.0,
            "v": a["avg_v"], "gap_v": a["gap_v"], "hr": a["avg_hr"], "peak_hr": a["peak_hr"],
            "ef": a["ef"], "steady_hr": a["steady_hr"], "steady_v": a["steady_gap_v"],
            "decoupling": a["decoupling"], "pace_cv": a["pace_cv"], "ascent": a["ascent"],
            "trimp": a["trimp"], "vdot": a["vdot"], "steady": a["steady"],
            "easy_min": a["dom"][0] / 60.0, "mod_min": a["dom"][1] / 60.0, "hard_min": a["dom"][2] / 60.0,
            "garmin_load": a["garmin_load"],
        }
        for i, z in enumerate(a["zones"]):
            row[f"z{i + 1}_min"] = z / 60.0
        for label, secs in a["best"].items():
            row[f"best_{label}"] = secs
        for key in LAB_KEYS:
            row[key] = f.get(key)
        bands = f.get("band_s")
        if bands:
            for i, secs in enumerate(bands):
                row[f"band{i}_min"] = secs / 60.0
        row["segs"] = f.get("segs")
        rows.append(row)
    runs = pd.DataFrame(rows).sort_values("start").reset_index(drop=True)
    runs["hour"] = runs["start"].dt.hour + runs["start"].dt.minute / 60.0
    runs["doy"] = runs["start"].dt.dayofyear
    runs["era"] = np.where(runs["product"].fillna("").str.contains("955"), "fr955", "fr235")

    days = pd.date_range(runs["date"].min(), pd.Timestamp(today), freq="D")
    daily = pd.DataFrame(index=days)
    r = runs[runs["run"]]
    agg = r.groupby("date").agg(
        km=("dist_km", "sum"), run_min=("moving_min", "sum"), n_runs=("id", "count"),
        longest_km=("dist_km", "max"), easy_min=("easy_min", "sum"), mod_min=("mod_min", "sum"),
        hard_min=("hard_min", "sum"), run_trimp=("trimp", "sum"), bout_min=("bout_s", lambda s: s.sum() / 60.0),
        strides=("stride_n", "sum"), ascent=("ascent", "sum"), treadmill_km=("dist_km", lambda s: 0.0),
    )
    band_cols = [c for c in runs.columns if c.startswith("band")]
    agg = agg.join(r.groupby("date")[band_cols].sum())
    daily = daily.join(agg).fillna(0.0)
    daily["trimp"] = runs.groupby("date")["trimp"].sum().reindex(days).fillna(0.0)
    daily["garmin_load"] = runs.groupby("date")["garmin_load"].sum().reindex(days).fillna(0.0)
    for key in HEALTH_KEYS:
        series = health.get(key)
        if series:
            daily[key] = pd.Series({pd.Timestamp(d): v for d, v in series.items()}).reindex(days)
    # Banister-style load states (also used by the dashboard)
    daily["ctl"] = daily["trimp"].ewm(alpha=1 / 42, adjust=False).mean()
    daily["atl"] = daily["trimp"].ewm(alpha=1 / 7, adjust=False).mean()
    daily["tsb"] = (daily["ctl"] - daily["atl"]).shift(1)
    return runs, daily, params
