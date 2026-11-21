"""A heat-adjusted aerobic fitness index from steady pace/heart-rate segments.

Every run contributes its steady 3-minute segments (speed, heart rate, minute
of the run). One regression separates:

  * heart rate        - faster at a higher heart rate, by a fitted slope
  * time in the run   - cardiac drift
  * season and hour   - a stand-in for heat and humidity, shared by all years
  * fitness           - a smooth curve through time (regression spline)

The fitness curve is then read as "pace at a reference heart rate under
reference conditions". With no temperature in the files, season and time of
day carry the heat effect; anything the athlete does on the same calendar
schedule every year would be mis-read as heat.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.interpolate import BSpline

REF_HR = 150.0
REF_MINUTE = 30.0
KNOT_DAYS = 42


def segments(runs: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for r in runs.itertuples():
        if not r.run or r.treadmill or not isinstance(r.segs, list):
            continue
        for seg in r.segs:
            minute, v, hr = seg[0], seg[1], seg[2]
            if 2.0 <= v <= 5.5 and 105 <= hr <= 190:
                rows.append((r.id, r.start, r.hour, r.doy, r.era, bool(r.strap_paired), bool(r.second_run), minute, v, hr,
                             seg[3] if len(seg) > 3 else None, seg[4] if len(seg) > 4 else None,
                             getattr(r, "temp_c", np.nan), getattr(r, "dew_c", np.nan)))
    return pd.DataFrame(rows, columns=["id", "start", "hour", "doy", "era", "strap", "second", "minute", "v", "hr",
                                       "power", "cad", "temp_c", "dew_c"])


def heat_index_f(temp_c, dew_c):
    """Temperature plus dew point in Fahrenheit: the runners' rule of thumb for heat stress
    (little effect up to about 100, then a growing slowdown)."""
    return np.asarray(temp_c, float) * 1.8 + 32 + np.asarray(dew_c, float) * 1.8 + 32


def _weather_terms(temp_c, dew_c) -> np.ndarray:
    """Raw (uncentred) weather features; NaN where the run has no weather."""
    s = heat_index_f(temp_c, dew_c)
    heat = np.clip(s - 100.0, 0, None) / 10.0
    cold = np.clip(10.0 - np.asarray(temp_c, float), 0, None) / 5.0
    return np.column_stack([heat, heat**2 / 10.0, cold])


WEATHER_NAMES = ["heat", "heat_sq", "cold"]


def _season_terms(doy: np.ndarray, hour: np.ndarray) -> np.ndarray:
    w = 2 * np.pi * doy / 365.25
    late = np.clip(hour - 6.0, 0, 12) / 6.0          # hours after 6 am, scaled
    summer = (1 - np.cos(w - 2 * np.pi * 20 / 365.25)) / 2  # ~0 mid-Jan, ~1 mid-Jul
    return np.column_stack([np.sin(w), np.cos(w), np.sin(2 * w), np.cos(2 * w), late, late * summer])


SEASON_NAMES = ["sin1", "cos1", "sin2", "cos2", "late", "late_x_summer"]


def _time_basis(t_days: np.ndarray, t_max: float) -> tuple[np.ndarray, np.ndarray]:
    inner = np.arange(KNOT_DAYS, t_max - KNOT_DAYS / 2, KNOT_DAYS)
    knots = np.concatenate(([0.0] * 4, inner, [t_max] * 4))
    n_basis = len(knots) - 4
    basis = BSpline.design_matrix(np.clip(t_days, 0, t_max - 1e-6), knots, 3).toarray()
    return basis, knots


def fit(runs: pd.DataFrame, today: pd.Timestamp, sensor_steps: bool = True, year_fe: bool = False,
        weather: bool = True) -> dict:
    """sensor_steps: estimate a step at the watch change and at the chest-strap start, so the
    curve is not credited with fitness that is really a change of sensor.
    year_fe: sensitivity run that replaces the smooth fitness curve with one level per year.
    weather: use measured temperature and dew point where the runs have them (`temp_c`/`dew_c`
    columns). Features are centred on the average run, so the curve reads "in your average
    conditions"; runs without weather get an indicator and no heat adjustment."""
    runs = runs.sort_values("start").copy()
    runs["second_run"] = runs.groupby("date").cumcount() > 0
    seg = segments(runs)
    t0 = seg["start"].min().normalize()
    t_max = float((today - t0).days + 1)
    t = (seg["start"] - t0).dt.total_seconds().to_numpy() / 86400.0
    # Heart rate enters twice. Between runs: how much faster a run is when its average heart
    # rate is higher (this is what converts every run to the reference heart rate; the watch
    # eras get separate slopes because the old optical sensor was noisier). Within a run: the
    # much flatter relation between a segment's heart rate and its pace.
    run_hr = seg.groupby("id")["hr"].transform("mean").to_numpy()
    hrm = (run_hr - REF_HR) / 10.0
    hrd = (seg["hr"].to_numpy() - run_hr) / 10.0
    new_watch = (seg["era"] == "fr955").to_numpy(float)
    drift = np.log(np.clip(seg["minute"].to_numpy(), 8, 240) / REF_MINUTE)
    season = _season_terms(seg["doy"].to_numpy(), seg["hour"].to_numpy())
    basis, knots = _time_basis(t, t_max)
    if year_fe:
        years = seg["start"].dt.year.to_numpy()
        basis = (years[:, None] == np.unique(years)[None, :]).astype(float)
    steps = np.column_stack([(seg["era"] == "fr955").to_numpy(float), seg["strap"].to_numpy(float)])
    if not sensor_steps:
        steps = steps[:, :0]
    second = seg["second"].to_numpy(float)
    wx = _weather_terms(seg["temp_c"], seg["dew_c"])
    has_wx = ~np.isnan(wx).any(axis=1)
    use_wx = weather and has_wx.sum() >= 200
    wx_mean = wx[has_wx].mean(axis=0) if has_wx.any() else np.zeros(wx.shape[1])
    if use_wx:
        wxc = np.where(has_wx[:, None], wx - wx_mean, 0.0)
        wx_cols = np.column_stack([wxc, (~has_wx).astype(float)])
    else:
        wx_cols = np.zeros((len(seg), 0))
    X = np.column_stack([basis, hrm, hrm**2, hrm * new_watch, hrd, drift, second, steps, wx_cols, season])
    y = np.log(seg["v"].to_numpy())
    # Light ridge on the spline's second differences keeps sparse stretches from wobbling.
    nb = basis.shape[1]
    D = np.diff(np.eye(nb), n=2, axis=0)
    P = np.zeros((X.shape[1], X.shape[1]))
    if not year_fe:
        P[:nb, :nb] = D.T @ D * 2.0
    # A negligible ridge on the covariates so a column that is all zero (e.g. never two runs in a
    # day, or no runs without weather) gets a zero coefficient instead of a singular matrix.
    P[nb:, nb:] += np.eye(X.shape[1] - nb) * 1e-8
    # Each run counts once regardless of how many segments it has.
    w = 1.0 / seg.groupby("id")["id"].transform("count").to_numpy()
    XtW = X.T * w
    beta = np.linalg.solve(XtW @ X + P, XtW @ y)
    resid = y - X @ beta
    step_names = ["step_fr955", "step_strap"] if sensor_steps else []
    wx_names = WEATHER_NAMES + ["no_weather"] if use_wx else []
    cov_names = ["hrm10", "hrm10_sq", "hrm10_x_fr955", "hrd10", "drift", "second_run"] + step_names + wx_names + SEASON_NAMES
    coefs = dict(zip(cov_names, beta[nb:]))
    ns = nb + 6 + len(step_names) + len(wx_names)  # index where the season terms start

    # Season/hour effects expressed relative to the average over the year at 6 am.
    doys = np.arange(1, 366)
    year_6am = _season_terms(doys, np.full(365, 6.0)) @ beta[ns:]
    ref_season = float(year_6am.mean())

    # Daily fitness curve.
    grid = np.arange(0, int(t_max))
    if year_fe:
        gy = pd.date_range(t0, periods=len(grid), freq="D").year.to_numpy()
        gb = (gy[:, None] == np.unique(seg["start"].dt.year)[None, :]).astype(float)
    else:
        gb = BSpline.design_matrix(np.clip(grid.astype(float), 0, t_max - 1e-6), knots, 3).toarray()
    log_v_ref = gb @ beta[:nb] + ref_season
    dates = pd.date_range(t0, periods=len(grid), freq="D")
    curve = pd.Series(np.exp(log_v_ref), index=dates, name="v_ref")

    # Per-run "observed fitness": speed each run implies at the reference HR and conditions.
    cov_part = X[:, nb:] @ beta[nb:]
    seg = seg.assign(log_v_adj=y - cov_part + ref_season, resid=resid, w=w)
    per_run = seg.groupby("id").agg(start=("start", "first"), log_v_adj=("log_v_adj", "mean"),
                                    resid=("resid", "mean"), n_seg=("id", "count"),
                                    seg_hr=("hr", "mean"), seg_v=("v", "mean"))
    per_run["v_adj"] = np.exp(per_run["log_v_adj"])
    per_run["day_effect_pct"] = per_run["resid"] * 100.0  # + means better than the fitness curve predicts

    month_effect = {}
    for month in range(1, 13):
        d = doys[(pd.to_datetime(doys - 1, unit="D", origin="2025-01-01").month == month)]
        month_effect[month] = float((np.exp(year_6am[d - 1].mean() - ref_season) - 1) * 100)
    hours = np.arange(5, 20)
    hour_effect = {}
    for label, doy in (("jan", 15), ("apr", 105), ("jul", 196), ("oct", 288)):
        vals = _season_terms(np.full(len(hours), doy), hours.astype(float)) @ beta[ns:]
        base = _season_terms(np.array([doy]), np.array([6.0])) @ beta[ns:]
        hour_effect[label] = {int(h): float((np.exp(v - base[0]) - 1) * 100) for h, v in zip(hours, vals)}

    weather_out = None
    if use_wx:
        bw = np.array([coefs[n] for n in WEATHER_NAMES])
        effect = lambda t_c, d_c: float((np.exp((_weather_terms([t_c], [d_c])[0] - wx_mean) @ bw) - 1) * 100)
        # Speed at the same heart rate along "temperature + dew point (F)", against any value of
        # 100 or below (where the heat terms are zero). The cold term is left out: it depends on
        # temperature alone and is reported separately.
        hc = lambda sv: max(sv - 100.0, 0.0) / 10.0
        heat_curve = {int(sv): float((np.exp(coefs["heat"] * hc(sv) + coefs["heat_sq"] * hc(sv) ** 2 / 10.0) - 1) * 100)
                      for sv in range(90, 176, 5)}
        run_wx = seg[has_wx].groupby("id")[["temp_c", "dew_c"]].first()
        weather_out = {
            "n_runs": int(run_wx.shape[0]), "n_runs_without": int(seg[~has_wx]["id"].nunique()),
            "coefs": {n: float(coefs[n]) for n in wx_names}, "heat_curve": heat_curve,
            "cold_pct_per_5c": float((np.exp(coefs["cold"]) - 1) * 100),
            "average": {"temp_c": float(run_wx["temp_c"].mean()), "dew_c": float(run_wx["dew_c"].mean())},
            "examples": {label: effect(t_c, d_c) for label, (t_c, d_c) in {
                "cool_dry": (12, 4), "mild": (18, 12), "warm_humid": (25, 22), "hot_humid": (29, 24)}.items()},
        }
    per_run = per_run.join(seg.groupby("id")[["temp_c", "dew_c"]].first())

    ss_tot = float(np.sum(w * (y - np.average(y, weights=w)) ** 2))
    return {"weather": weather_out,
        "segments": seg, "per_run": per_run, "curve": curve, "coefs": coefs,
        "r2": 1 - float(np.sum(w * resid**2)) / ss_tot, "n_segments": len(seg), "n_runs": int(per_run.shape[0]),
        "hr_slope_pct_per_10bpm": float((np.exp(coefs["hrm10"]) - 1) * 100),
        "hr_slope_new_watch_pct_per_10bpm": float((np.exp(coefs["hrm10"] + coefs["hrm10_x_fr955"]) - 1) * 100),
        "hr_slope_within_run_pct_per_10bpm": float((np.exp(coefs["hrd10"]) - 1) * 100),
        "drift_pct_per_doubling": float((np.exp(coefs["drift"] * np.log(2)) - 1) * 100),
        "month_effect_pct": month_effect, "hour_effect_pct": hour_effect,
        "resid_sd_run_pct": float(per_run["resid"].std() * 100),
    }
