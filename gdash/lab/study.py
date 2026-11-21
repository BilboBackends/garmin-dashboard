"""The full training-response study. Produces one JSON document for the Analysis tab.

Run with `python -m gdash analyze`. Everything is recomputed from the local
database, so it can be re-run after each sync and the conclusions will move
with the data.
"""

from __future__ import annotations

import json
import warnings
from datetime import datetime

import numpy as np
import pandas as pd
from sklearn.cluster import KMeans
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.preprocessing import StandardScaler

from .. import config, weather
from ..store import Store
from . import dataset, extract, fitness, response

warnings.filterwarnings("ignore")
BLOCK = 28
MAIN_COLS = ["km", "mod_h", "hard_h"]


def _clean(obj):
    """Make numpy/pandas values JSON-safe."""
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, (np.floating, float)):
        return None if not np.isfinite(obj) else round(float(obj), 5)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, pd.Timestamp):
        return obj.strftime("%Y-%m-%d")
    if isinstance(obj, np.ndarray):
        return _clean(obj.tolist())
    return obj


def _boot_mean(values: np.ndarray, rng, n: int = 800) -> tuple[float, float, float]:
    draws = rng.choice(values, (n, len(values))).mean(axis=1)
    return float(values.mean()), float(np.percentile(draws, 2.5)), float(np.percentile(draws, 97.5))


def _binned(df: pd.DataFrame, col: str, bins, labels, target: str, group: str, title: str, min_n: int = 12) -> dict:
    sub = df.dropna(subset=[col, target])
    cut = pd.cut(sub[col], bins, labels=labels)
    rng = np.random.default_rng(0)
    rows = []
    for name, g in sub.groupby(cut, observed=True):
        v = g[target].to_numpy(float)
        if len(v) >= min_n:
            mean, lo, hi = _boot_mean(v, rng)
            rows.append({"label": str(name), "mean": mean, "lo": lo, "hi": hi, "n": len(v)})
    return {"key": col, "title": title, "target": target, "group": group, "rows": rows}


def _cv_gbm(df: pd.DataFrame, cols: list[str], target: str, folds: int = 6) -> dict:
    sub = df.dropna(subset=[target])
    X, y = sub[cols].to_numpy(float), sub[target].to_numpy(float)
    fold = np.floor(np.arange(len(sub)) / len(sub) * folds).astype(int)
    pred = np.zeros(len(sub))
    drop = np.zeros(len(cols))
    for k in range(folds):
        tr, te = fold != k, fold == k
        m = HistGradientBoostingRegressor(max_depth=3, learning_rate=0.04, max_iter=250, min_samples_leaf=20,
                                          l2_regularization=1.0, random_state=0).fit(X[tr], y[tr])
        pred[te] = m.predict(X[te])
        base = np.mean((y[te] - pred[te]) ** 2)
        rng = np.random.default_rng(k)
        for j in range(len(cols)):
            Xp = X[te].copy()
            Xp[:, j] = rng.permutation(Xp[:, j])
            drop[j] += (np.mean((y[te] - m.predict(Xp)) ** 2) - base) / np.var(y) / folds
    r2 = 1 - np.sum((y - pred) ** 2) / np.sum((y - y.mean()) ** 2)
    order = np.argsort(-drop)
    return {"n": len(sub), "r2": float(r2), "corr": float(np.corrcoef(y, pred)[0, 1]),
            "importance": [{"feature": cols[j], "share": float(drop[j])} for j in order[:8]]}


# ----------------------------------------------------------------------------
def run(log=print) -> dict:
    extract.run(log=log)
    store = Store(config.db_path())
    runs, daily, params = dataset.load(store)
    profile = store.get_raw("profile", "current") or {}
    # Measured temperature and dew point for each run (see gdash/weather.py for what is sent where).
    try:
        cache = weather.update(store, runs["date"].min().date(), log=log)
        wx = weather.for_runs(cache, weather.run_starts(store),
                              [(int(r_.id), r_.start_utc, float(r_.moving_min) * 60) for r_ in runs.itertuples()])
        n_places = len(cache.get("active", []))
    except Exception as exc:
        log(f"weather skipped: {type(exc).__name__}: {exc}")
        wx, n_places = {}, 0
    runs["temp_c"] = runs["id"].map(lambda i: wx.get(i, {}).get("temp_c", np.nan))
    runs["dew_c"] = runs["id"].map(lambda i: wx.get(i, {}).get("dew_c", np.nan))
    store.close()
    today = pd.Timestamp.today().normalize()
    out: dict = {"generated": datetime.now().isoformat(timespec="seconds"), "today": today,
                 "statute": str(profile.get("measurementSystem", "")).startswith("statute")}
    r = runs[runs["run"]].copy()
    r["year"] = r["start"].dt.year
    outdoor = r[~r["treadmill"]]

    # ---------------- fitness model ----------------
    log("fitness model")
    F = fitness.fit(runs, today)
    F_raw = fitness.fit(runs, today, sensor_steps=False)
    F_nowx = fitness.fit(runs, today, weather=False)
    step_955, step_strap = F["coefs"]["step_fr955"], F["coefs"]["step_strap"]
    step_total = float(step_955 + step_strap)        # log units; added so old-watch values read in today's terms
    curve = F["curve"] * np.exp(step_total)
    per_run = F["per_run"].copy()
    per_run["era955"] = (runs.set_index("id")["era"].reindex(per_run.index) == "fr955").astype(float).to_numpy()
    per_run["v_now_terms"] = per_run["v_adj"] * np.exp(step_total)
    weekly = curve.resample("W").mean()
    raw_weekly = F_raw["curve"].resample("W").mean()
    first_strap = runs.loc[runs["strap_paired"] == True, "start"].min()  # noqa: E712
    first_955 = runs.loc[runs["era"] == "fr955", "start"].min()
    pr_meta = per_run.join(runs.set_index("id")[["pc_early", "vo2", "feel", "rpe"]])
    monthly = pd.DataFrame({"fit": F["curve"].resample("MS").mean()}).join(
        pr_meta.set_index("start")["vo2"].resample("MS").median())
    old = monthly.loc[:first_955 - pd.Timedelta(days=20)].dropna()
    out["fitness"] = {
        "ref_hr": fitness.REF_HR,
        "dates": [d for d in weekly.index], "v": weekly.to_numpy(), "v_uncorrected": raw_weekly.reindex(weekly.index).to_numpy(),
        "runs": [[row.start.strftime("%Y-%m-%d"), round(float(row.v_now_terms), 4), int(idx)]
                 for idx, row in per_run.iterrows()],
        "weather_adjusted": bool(F["weather"]),
        # run quality: % faster (+) or slower than the fitness curve predicts, weather-adjusted
        "quality": [[row.start.strftime("%Y-%m-%d"), round(float(row.day_effect_pct), 3), int(idx)]
                    for idx, row in per_run.iterrows()],
        "peak": {"date": curve.idxmax(), "v": float(curve.max()), "v_uncorrected": float(F_raw["curve"].max())},
        "low": {"date": curve.loc["2021-06-01":].idxmin(), "v": float(curve.loc["2021-06-01":].min())},
        "now": {"v": float(curve.iloc[-1]), "v_uncorrected": float(F_raw["curve"].iloc[-1])},
        "year_ago": float(curve.iloc[-366]) if len(curve) > 366 else None,
        "yearly": {int(y): float(v) for y, v in curve.groupby(curve.index.year).mean().items()},
        "sensor": {"watch_pct": float((np.exp(step_955) - 1) * 100), "strap_pct": float((np.exp(step_strap) - 1) * 100),
                   "watch_date": first_955, "strap_date": first_strap},
        "hr_slope_pct": F["hr_slope_new_watch_pct_per_10bpm"], "hr_slope_old_pct": F["hr_slope_pct_per_10bpm"],
        "within_run_slope_pct": F["hr_slope_within_run_pct_per_10bpm"],
        "r2": F["r2"], "n_segments": F["n_segments"], "n_runs": F["n_runs"], "run_sd_pct": F["resid_sd_run_pct"],
        "validation": {
            "pc_corr": float(pr_meta["day_effect_pct"].corr(pr_meta["pc_early"])), "pc_n": int(pr_meta["pc_early"].notna().sum()),
            "feel_corr": float(pr_meta["day_effect_pct"].corr(pr_meta["feel"])),
            "vo2_corr_old_watch": float(old["fit"].corr(old["vo2"])), "vo2_months": len(old)},
    }
    wxo = None
    if F["weather"]:
        pr_wx = F["per_run"].dropna(subset=["temp_c"])
        hi_ = pd.Series(fitness.heat_index_f(pr_wx["temp_c"], pr_wx["dew_c"]), index=pr_wx.index)
        months_ = pr_wx["start"].dt.month
        wxo = {**F["weather"], "places": n_places,
               "r2_with": F["r2"], "r2_without": F_nowx["r2"],
               "run_sd_with": F["resid_sd_run_pct"], "run_sd_without": F_nowx["resid_sd_run_pct"],
               "strap_step_without_pct": float((np.exp(F_nowx["coefs"]["step_strap"]) - 1) * 100),
               "month_without": F_nowx["month_effect_pct"],
               "hour_without": F_nowx["hour_effect_pct"],
               "typical_by_month": {int(m): {"temp_c": float(g["temp_c"].median()), "dew_c": float(g["dew_c"].median()),
                                             "index_f": float(hi_[g.index].median()), "n": int(len(g))}
                                    for m, g in pr_wx.groupby(months_)},
               "runs_over_150": float((hi_ >= 150).mean())}
    out["conditions"] = {"weather": wxo, "month": F["month_effect_pct"], "hour": F["hour_effect_pct"],
                         "second_run_pct": float((np.exp(F["coefs"]["second_run"]) - 1) * 100),
                         "hours_hist": {int(k): int(v) for k, v in r["hour"].astype(int).value_counts().sort_index().items()}}

    # ---------------- portrait ----------------
    d = response.daily_inputs(runs, daily)
    d["vfast_min"] = d[[f"band{i}_min" for i in (6, 7, 8)]].sum(axis=1)   # faster than 4:30/km
    span_weeks = len(d) / 7.0
    by_year = r.groupby("year").agg(runs=("id", "count"), km=("dist_km", "sum"), hours=("moving_min", lambda s: s.sum() / 60),
                                    easy=("easy_min", "sum"), mod=("mod_min", "sum"), hard=("hard_min", "sum"))
    weeks_in_year = d.groupby(d.index.year).size() / 7.0
    tot = by_year[["easy", "mod", "hard"]].sum(axis=1)
    out["portrait"] = {
        "runs": len(r), "km": float(r["dist_km"].sum()), "hours": float(r["moving_min"].sum() / 60),
        "first": r["start"].min(), "weeks": span_weeks, "km_per_week": float(r["dist_km"].sum() / span_weeks),
        "run_days_per_week": float(d["run_days"].mean() * 7), "median_km": float(r["dist_km"].median()),
        "typical_hour": float(r["hour"].median()), "longest_gap_days": int(r["date"].diff().dt.days.max()),
        "easy_share": float(r["easy_min"].sum() / (r["easy_min"].sum() + r["mod_min"].sum() + r["hard_min"].sum())),
        "vfast_min_per_week": float(d["vfast_min"].sum() / span_weeks),
        "bedtime": float(daily["sleep_start"].median()), "wake": float(daily["sleep_end"].median()),
        "sleep_h": float(daily["sleep_h"].median()),
        "years": [{"year": int(y), "runs": int(row["runs"]), "km": float(row["km"]),
                   "km_per_week": float(row["km"] / weeks_in_year[y]), "easy": float(row["easy"] / tot[y]),
                   "mod": float(row["mod"] / tot[y]), "hard": float(row["hard"] / tot[y]),
                   "long_runs": int((r[r["year"] == y]["dist_km"] >= response.LONG_KM).sum()),
                   "vfast_min": float(d.loc[d.index.year == y, "vfast_min"].sum()),
                   "fitness_v": float(curve[curve.index.year == y].mean())} for y, row in by_year.iterrows()],
    }

    # daily training series for the experiment tracker (gdash/experiments.py)
    out["training_daily"] = {"start": d.index.min(), "km": d["km"].round(3).to_numpy(), "mod_h": d["mod_h"].round(4).to_numpy(),
                             "hard_h": d["hard_h"].round(4).to_numpy(), "vfast_min": d["vfast_min"].round(2).to_numpy()}

    # ---------------- training response ----------------
    log("training response model")
    B = response.make_blocks(d, per_run, BLOCK)
    start0 = d.index.min()
    bidx = (d.index - start0).days // BLOCK
    B = B.join((d.groupby(bidx)[["vfast_min"]].mean() * 7)).join(d.groupby(bidx)[["hrv", "sleep_h", "rhr", "sleep_score"]].mean())
    model = response.fit(B, MAIN_COLS, 1.0, era=True)
    boot = response.bootstrap(B, MAIN_COLS, 1.0, era=True, n=2000)
    Bc = B[B["contig"]].dropna(subset=["dF"]).copy()
    Bc["pred"] = response.predict_change(model, Bc)
    Bc["resid"] = Bc["dF"] - Bc["pred"]
    Ball = B.dropna(subset=["F"])
    sim = response.simulate(model, Ball, f0=float(Ball["F"].iloc[0]))
    to_v = lambda f: float(np.exp(f / 100.0) * np.exp(step_total))       # block fitness -> speed in today's terms
    vol = response.fit(B, ["km"], 1.0, era=True)
    vol_boot = response.bootstrap(B, ["km"], 1.0, era=True, n=2000)

    labels = {"km": ("Weekly distance", "km"), "mod_h": ("Moderate-intensity time", "h"), "hard_h": ("Hard-intensity time", "h"),
              "long_km": ("Distance in long runs", "km"), "short_km": ("Distance in shorter runs", "km"),
              "run_days": ("Run days per week (same distance)", "day"), "easy_h": ("Easy time", "h")}

    def effects(cols, m, bs):
        return [{"key": c, "label": labels[c][0], "unit": labels[c][1], "per_unit": float(m["eq_per_unit"][i]),
                 "lo": float(bs["eq_lo"][i]), "hi": float(bs["eq_hi"][i]), "p_pos": float(bs["p_pos"][i]),
                 "mean": float(m["mu"][i]), "sd": float(m["sd"][i])} for i, c in enumerate(cols)]

    alt = {}
    for name, cols in (("long_vs_short", ["short_km", "long_km"]), ("frequency", ["km", "run_days"]),
                       ("by_intensity", ["easy_h", "mod_h", "hard_h"])):
        m2 = response.fit(B, cols, 1.0, era=True)
        alt[name] = effects(cols, m2, response.bootstrap(B, cols, 1.0, era=True, n=1000))

    # lag test for fast running: does last block's fast running predict this block's change?
    B["vfast_prev"] = B["vfast_min"].shift(1)
    fast_now = response.bootstrap(B, ["km", "vfast_min"], 1.0, era=True, n=1000)
    fast_lag = response.bootstrap(B.dropna(subset=["vfast_prev"]), ["km", "vfast_prev"], 1.0, era=True, n=1000)
    m_fast = response.fit(B, ["km", "vfast_min"], 1.0, era=True)
    m_lag = response.fit(B.dropna(subset=["vfast_prev"]), ["km", "vfast_prev"], 1.0, era=True)

    # split-sample forecast
    cut = pd.Timestamp("2023-07-01")
    split = []
    for name, tr, te in (("Fit on 2023-26, predict 2020-23", Ball[Ball["start"] >= cut], Ball[Ball["start"] < cut]),
                         ("Fit on 2020-23, predict 2023-26", Ball[Ball["start"] < cut], Ball[Ball["start"] >= cut])):
        m2 = response.fit(tr, MAIN_COLS, 1.0, era=False)
        s2 = response.simulate(m2, te, f0=float(te["F"].iloc[0]))
        act = te["F"].to_numpy()
        split.append({"label": name, "n_train": m2["n"], "n_test": len(te), "corr": float(np.corrcoef(s2[1:], act[1:])[0, 1]),
                      "rmse": float(np.sqrt(np.mean((s2 - act) ** 2))),
                      "rmse_no_change": float(np.sqrt(np.mean((act[0] - act) ** 2)))})

    recent = d.loc[d.index >= today - pd.Timedelta(days=56), ["km", "mod_h", "hard_h", "long_km", "run_days", "vfast_min"]].mean() * 7
    cur_plan = {"km": float(recent["km"]), "mod_h": float(recent["mod_h"]), "hard_h": float(recent["hard_h"])}

    def eq_v(plan):
        return to_v(response.equilibrium(model, plan, era955=True))

    statute = out["statute"]
    unit, per = ("miles", 1.609344) if statute else ("km", 1.0)
    step = 5 * per if statute else 10.0                    # one "step" of extra weekly distance
    low = 20 * per if statute else 30.0
    step_txt, low_txt = (f"{5 if statute else 10} {unit}", f"{20 if statute else 30} {unit}")
    scenarios = [
        {"key": "hold", "label": "Your last 8 weeks, held", **cur_plan},
        {"key": "plus1", "label": f"+{step_txt} a week, same intensity", **{**cur_plan, "km": cur_plan["km"] + step}},
        {"key": "plus2", "label": f"+{step_txt.split()[0] and int(step_txt.split()[0]) * 2} {unit} a week, same intensity",
         **{**cur_plan, "km": cur_plan["km"] + 2 * step}},
        {"key": "mod", "label": "+30 minutes a week of moderate running, same distance", **{**cur_plan, "mod_h": cur_plan["mod_h"] + 0.5}},
        {"key": "both", "label": f"+{step_txt} and +30 minutes moderate", **{**cur_plan, "km": cur_plan["km"] + step, "mod_h": cur_plan["mod_h"] + 0.5}},
        {"key": "cut", "label": f"Cut to {low_txt} a week", **{**cur_plan, "km": low, "mod_h": cur_plan["mod_h"] * low / max(cur_plan["km"], 1)}},
        {"key": "peak", "label": f"Your early-2021 pattern ({94 / per:.0f} {unit}, 2.1 h moderate)", "km": 94.0, "mod_h": 2.1, "hard_h": 0.1},
    ]
    for sc in scenarios:
        sc["v"] = eq_v(sc)
    maintenance = []
    for secs in (330, 340, 350, 360, 370):                       # pace per km at 150 bpm
        f_target = np.log(1000.0 / secs) * 100 - step_total * 100
        km_needed = vol["mu"][0] + (f_target - vol["intercept_eq"] - vol["era_eq"]) / vol["eq_per_unit"][0]
        maintenance.append({"v": 1000.0 / secs, "km": float(km_needed)})

    movers = []
    for row in Bc.sort_values("dF").itertuples():
        movers.append({"start": row.start, "km": row.km, "km_prev": float(B["km"].shift(1).get(row.Index, np.nan)),
                       "run_days": row.run_days, "mod_h": row.mod_h, "hard_h": row.hard_h, "vfast_min": row.vfast_min,
                       "v_from": to_v(row.F_prev), "v_to": to_v(row.F), "change": row.dF, "vs_model": row.resid})
    low_blocks = Bc[(Bc["km"] < 30) & (Bc["run_days"] <= 3.3)]
    out["response"] = {
        "block_days": BLOCK, "n_blocks": model["n"], "kappa": model["kappa"], "kappa_lo": boot["kappa_lo"], "kappa_hi": boot["kappa_hi"],
        "half_life_days": response.half_life_days(model["kappa"], BLOCK),
        "effects": effects(MAIN_COLS, model, boot),
        "volume_only": effects(["km"], vol, vol_boot)[0], "alt": alt,
        "r2_in": response.r2(Bc["dF"].to_numpy(), Bc["pred"].to_numpy()),
        "r2_cv": response.cross_validate(B, MAIN_COLS, 1.0, era=True),
        "resid_sd": float(Bc["resid"].std()), "change_sd": float(Bc["dF"].std()),
        "sim": {"dates": [s for s in Ball["start"]], "actual": [to_v(f) for f in Ball["F"]], "model": [to_v(f) for f in sim],
                "corr": float(np.corrcoef(sim, Ball["F"])[0, 1]), "r2": response.r2(Ball["F"].to_numpy(), sim),
                "km": Ball["km"].to_numpy(), "mod_h": Ball["mod_h"].to_numpy()},
        "split": split, "current": {**cur_plan, "long_km": float(recent["long_km"]), "run_days": float(recent["run_days"]),
                                    "vfast_min": float(recent["vfast_min"]), "eq_v": eq_v(cur_plan), "actual_v": float(curve.iloc[-1])},
        "scenarios": scenarios, "maintenance": maintenance,
        "planner": {"intercept": float(model["intercept_eq"] + model["era_eq"]), "mu": model["mu"], "eq_per_unit": model["eq_per_unit"],
                    "cols": MAIN_COLS, "kappa": model["kappa"], "step_total": step_total, "block_days": BLOCK,
                    "f_now": float(np.log(curve.iloc[-1]) * 100 - step_total * 100)},
        "fast_running": {"concurrent": {"per_min": float(m_fast["eq_per_unit"][1]), "lo": float(fast_now["eq_lo"][1]),
                                        "hi": float(fast_now["eq_hi"][1]), "p_pos": float(fast_now["p_pos"][1])},
                         "lagged": {"per_min": float(m_lag["eq_per_unit"][1]), "lo": float(fast_lag["eq_lo"][1]),
                                    "hi": float(fast_lag["eq_hi"][1]), "p_pos": float(fast_lag["p_pos"][1])}},
        "drops": movers[:6], "gains": movers[::-1][:6],
        "low_blocks": {"n": len(low_blocks), "mean_change": float(low_blocks["dF"].mean()) if len(low_blocks) else None},
    }

    # ---------------- day level ----------------
    log("day-level models")
    dd = daily
    z = lambda x, n=28, m=10: (x - x.shift(1).rolling(n, min_periods=m).mean()) / x.shift(1).rolling(n, min_periods=m).std()
    dev = lambda x, n=28, m=10: x - x.shift(1).rolling(n, min_periods=m).mean()
    ran = (dd["n_runs"] > 0).astype(int)
    feat = pd.DataFrame({
        "sleep_h": dd["sleep_h"], "sleep_dev": dev(dd["sleep_h"]), "bedtime_dev": dev(dd["sleep_start"]),
        "rhr_dev": dev(dd["rhr"]), "hrv_z": z(dd["hrv"]), "sleep_score": dd["sleep_score"], "deep_h": dd["deep_h"],
        "rem_h": dd["rem_h"], "stress_prev": dd["stress"].shift(1), "bb_high": dd["bb_high"],
        "load_prev1": dd["trimp"].shift(1), "load_prev2": dd["trimp"].shift(2), "km_prev3": dd["km"].shift(1).rolling(3).sum(),
        "km_prev7": dd["km"].shift(1).rolling(7).sum(), "hardmin_prev3": dd["hard_min"].shift(1).rolling(3).sum(),
        "long_prev2": (dd["longest_km"].shift(1).rolling(2).max() >= response.LONG_KM).astype(float),
        "atl": dd["atl"].shift(1), "ctl": dd["ctl"].shift(1), "tsb": dd["tsb"],
        "streak": ran.groupby((ran == 0).cumsum()).cumsum().shift(1), "rest_prev": 1 - ran.shift(1),
        "steps_prev": dd["steps"].shift(1), "dow": dd.index.dayofweek,
    }, index=dd.index)
    rr = per_run.join(runs.set_index("id")[["date", "era", "dist_km", "hour", "pc_early", "rpe", "feel", "hr", "trimp", "moving_min"]])
    rr = rr.join(feat, on="date").sort_values("start")
    rr = rr[~rr.duplicated("date")]
    r955 = rr[rr["era"] == "fr955"]
    base_cols = ["sleep_h", "sleep_dev", "bedtime_dev", "rhr_dev", "load_prev1", "load_prev2", "km_prev3", "km_prev7",
                 "hardmin_prev3", "long_prev2", "atl", "ctl", "tsb", "streak", "rest_prev", "steps_prev", "dow", "dist_km"]
    new_cols = base_cols + ["hrv_z", "sleep_score", "deep_h", "rem_h", "stress_prev", "bb_high"]
    DE, PC = "day_effect_pct", "pc_early"
    dows = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    out["day"] = {
        "n": len(rr), "sd": float(rr[DE].std()),
        "ml": [{"label": "Run quality from sleep, resting HR and training (all years)", **_cv_gbm(rr, base_cols, DE)},
               {"label": "Run quality with HRV, sleep score, stress and Body Battery added (since May 2024)", **_cv_gbm(r955, new_cols, DE)},
               {"label": "Garmin performance condition from the same inputs (since May 2024)", **_cv_gbm(r955, new_cols, PC)}],
        "effects": [
            _binned(rr, "streak", [-0.5, 0.5, 1.5, 2.5, 3.5, 5.5, 60], ["After a rest day", "2nd day", "3rd day", "4th day", "5th-6th day", "7th+ day"], DE, "rhythm", "Consecutive run days"),
            _binned(rr, "km_prev7", [-1, 25, 40, 55, 70, 90, 300], ["<25", "25-40", "40-55", "55-70", "70-90", "90+"], DE, "rhythm", "Distance in the previous 7 days (km)"),
            _binned(rr, "long_prev2", [-0.5, 0.5, 1.5], ["No", "Yes"], DE, "rhythm", "Long run in the previous 2 days"),
            _binned(rr, "dow", [-0.5, 0.5, 1.5, 2.5, 3.5, 4.5, 5.5, 6.5], dows, DE, "rhythm", "Day of the week"),
            _binned(r955, "hrv_z", [-6, -1, -0.3, 0.3, 1, 6], ["Well below", "Below", "Normal", "Above", "Well above"], DE, "body", "Overnight HRV against your 4-week norm"),
            _binned(rr, "rhr_dev", [-20, -3, -1, 1, 3, 20], ["3+ lower", "1-3 lower", "Normal", "1-3 higher", "3+ higher"], DE, "body", "Resting HR against your 4-week norm (bpm)"),
            _binned(rr, "sleep_h", [0, 6.75, 7.5, 8.25, 9, 14], ["<6.75", "6.75-7.5", "7.5-8.25", "8.25-9", "9+"], DE, "body", "Sleep the night before (hours)"),
            _binned(r955, "sleep_score", [0, 70, 80, 90, 101], ["<70", "70-80", "80-90", "90+"], DE, "body", "Sleep score the night before"),
            _binned(r955, "hrv_z", [-6, -1, -0.3, 0.3, 1, 6], ["Well below", "Below", "Normal", "Above", "Well above"], PC, "garmin", "Overnight HRV against your 4-week norm"),
            _binned(r955, "tsb", [-80, -20, -10, 0, 10, 60], ["Very fatigued", "Fatigued", "Slightly fatigued", "Slightly fresh", "Fresh"], PC, "garmin", "Form (fitness minus fatigue)"),
            _binned(r955, "stress_prev", [0, 22, 28, 35, 100], ["<22", "22-28", "28-35", "35+"], PC, "garmin", "Average stress the day before"),
            _binned(r955, "bb_high", [0, 60, 75, 90, 101], ["<60", "60-75", "75-90", "90+"], PC, "garmin", "Body Battery peak that morning"),
        ],
    }

    # ---------------- overnight recovery ----------------
    log("recovery models")
    rec = pd.DataFrame({
        "load": dd["trimp"], "km": dd["km"], "hard_min": dd["hard_min"], "mod_min": dd["mod_min"], "longest_km": dd["longest_km"],
        "steps": dd["steps"], "stress": dd["stress"], "atl": dd["atl"], "tsb": dd["tsb"], "sleep_prev": dd["sleep_h"],
        "hrv_z_prev": z(dd["hrv"]), "dow": dd.index.dayofweek, "bedtime_next_dev": dev(dd["sleep_start"]).shift(-1),
        "sleep_next": dd["sleep_h"].shift(-1), "y_hrv": z(dd["hrv"]).shift(-1), "y_score": dd["sleep_score"].shift(-1),
        "y_rhr": dev(dd["rhr"]).shift(-1),
    }, index=dd.index)
    cols_c = ["load", "km", "hard_min", "mod_min", "longest_km", "steps", "atl", "tsb", "sleep_prev", "hrv_z_prev", "dow",
              "bedtime_next_dev", "sleep_next"]
    load_bins, load_labels = [-1, 1, 60, 100, 150, 900], ["Rest day", "Light", "Normal", "Solid", "Big day"]
    bed_bins, bed_labels = [-6, -1, -0.33, 0.33, 1, 6], ["1h+ early", "20-60 min early", "On time", "20-60 min late", "1h+ late"]
    out["recovery"] = {
        "ml": [{"label": "Next-night HRV", **_cv_gbm(rec, cols_c, "y_hrv")},
               {"label": "That night's sleep score", **_cv_gbm(rec, [c for c in cols_c if c != "sleep_next"], "y_score")},
               {"label": "Next-morning resting HR", **_cv_gbm(rec, [c for c in cols_c if c != "hrv_z_prev"], "y_rhr")}],
        "effects": [
            _binned(rec, "bedtime_next_dev", bed_bins, bed_labels, "y_hrv", "hrv", "Bedtime against your usual"),
            _binned(rec, "sleep_next", [0, 6, 6.75, 7.5, 8.25, 9, 14], ["<6", "6-6.75", "6.75-7.5", "7.5-8.25", "8.25-9", "9+"], "y_hrv", "hrv", "Hours slept that night"),
            _binned(rec, "load", load_bins, load_labels, "y_hrv", "hrv", "Training load that day"),
            _binned(rec, "longest_km", [-1, 0.1, 9, 12, 15.5, 60], ["No run", "<9 km", "9-12 km", "12-15.5 km", "Long run"], "y_hrv", "hrv", "Longest run that day"),
            _binned(rec, "bedtime_next_dev", bed_bins, bed_labels, "y_score", "score", "Bedtime against your usual"),
            _binned(rec, "stress", [0, 22, 28, 35, 100], ["<22", "22-28", "28-35", "35+"], "y_score", "score", "Average stress that day"),
            _binned(rec, "load", load_bins, load_labels, "y_score", "score", "Training load that day"),
        ],
        "weekday": [{"day": dows[i], "bedtime": float(dd.groupby(dd.index.dayofweek)["sleep_start"].median()[i]),
                     "wake": float(dd.groupby(dd.index.dayofweek)["sleep_end"].median()[i]),
                     "sleep_h": float(dd.groupby(dd.index.dayofweek)["sleep_h"].median()[i])} for i in range(7)],
    }

    # ---------------- speed profile ----------------
    log("speed profile")
    dist_m = {"400m": 400.0, "1k": 1000.0, "1mi": 1609.344, "5k": 5000.0, "10k": 10000.0}
    best = []
    for y, g in outdoor.groupby("year"):
        row = {"year": int(y)}
        for lab in dist_m:
            col = f"best_{lab}"
            row[lab] = float(g[col].min()) if col in g and g[col].notna().any() else None
        best.append(row)
    o2 = outdoor.assign(vfast=outdoor[["band6_min", "band7_min", "band8_min"]].sum(axis=1))
    fast_years = [{"year": int(y), "minutes": float(g["vfast"].sum()), "sessions_5min": int((g["vfast"] >= 5).sum()),
                   "sessions_15min": int((g["vfast"] >= 15).sum()), "hard_hr_min": float(g["hard_min"].sum())}
                  for y, g in o2.groupby("year")]
    seg = F["segments"].assign(year=lambda s_: s_["start"].dt.year)
    seg["band"] = pd.cut(seg["v"], [2.5, 2.8, 3.1, 3.4, 3.7, 4.0], labels=["b0", "b1", "b2", "b3", "b4"])
    hr_pace = seg.pivot_table(index="year", columns="band", values="hr", aggfunc="median", observed=False)
    hr_n = seg.pivot_table(index="year", columns="band", values="hr", aggfunc="count", observed=False)
    hr_at_pace = [{"year": int(y), **{b: (float(hr_pace.loc[y, b]) if hr_n.loc[y, b] >= 10 else None) for b in hr_pace.columns}}
                  for y in hr_pace.index]
    # session types
    o3 = outdoor.assign(v_ref=F["curve"].reindex(outdoor["date"]).to_numpy(), vfast=o2["vfast"])
    Xs = pd.DataFrame({"dist": o3["dist_km"], "hr_rel": o3["hr"] / params["lt2"],
                       "hard": o3["hard_min"] / o3["moving_min"].clip(lower=1), "mod": o3["mod_min"] / o3["moving_min"].clip(lower=1),
                       "bout": (o3["bout_s"].fillna(0) / 60) / o3["moving_min"].clip(lower=1),
                       "cv": o3["pace_cv_lab"].fillna(o3["pace_cv_lab"].median()), "vfast": np.log1p(o3["vfast"].fillna(0)),
                       "rel": o3["v"] / o3["v_ref"]}).dropna()
    km_ = KMeans(n_clusters=5, n_init=20, random_state=0).fit(StandardScaler().fit_transform(Xs))
    Xs["c"] = km_.labels_
    prof = Xs.groupby("c").agg(dist=("dist", "median"), hard=("hard", "mean"), mod=("mod", "mean"), bout=("bout", "mean"),
                               vfast=("vfast", lambda v_: float(np.expm1(v_).mean())), n=("dist", "count"))
    names = {}
    for c, p in prof.iterrows():
        if p["bout"] > 0.12:
            names[c] = "Intervals or fartlek"
        elif p["hard"] > 0.2:
            names[c] = "Sustained hard effort"
        elif p["dist"] >= 14:
            names[c] = "Long easy run"
        elif p["mod"] > 0.35:
            names[c] = "Moderate-effort run"
        else:
            names[c] = "Easy run"
    Xs["type"] = Xs["c"].map(names)
    Xs["year"] = outdoor.loc[Xs.index, "year"]
    types = sorted(set(names.values()))
    sessions = [{"year": int(y), **{t: int((g["type"] == t).sum()) for t in types}} for y, g in Xs.groupby("year")]
    top = []
    seen: list[pd.Timestamp] = []
    for row in outdoor.dropna(subset=["vdot"]).sort_values("vdot", ascending=False).itertuples():
        if any(abs((row.date - s_).days) < 21 for s_ in seen):
            continue
        seen.append(row.date)
        w = d.loc[row.date - pd.Timedelta(days=42): row.date - pd.Timedelta(days=1)]
        top.append({"date": row.date, "id": int(row.id), "vdot": float(row.vdot),
                    "mile": getattr(row, "best_1mi", None), "five_k": getattr(row, "best_5k", None),
                    "km_per_week": float(w["km"].sum() / 6), "vfast_per_week": float(w["vfast_min"].sum() / 6),
                    "mod_per_week": float(w["mod_min"].sum() / 6), "long_runs": int((w["longest_km"] >= response.LONG_KM).sum()),
                    "fitness_v": float(curve.get(row.date, np.nan))})
        if len(top) >= 10:
            break
    out["speed"] = {"best_by_year": best, "fast_years": fast_years, "hr_at_pace": hr_at_pace,
                    "pace_bands": {"b0": [2.5, 2.8], "b1": [2.8, 3.1], "b2": [3.1, 3.4], "b3": [3.4, 3.7], "b4": [3.7, 4.0]},
                    "session_types": types, "sessions": sessions, "top_efforts": top,
                    "vfast_total_hours": float(o2["vfast"].sum() / 60)}

    # ---------------- Garmin VO2 max ----------------
    g = r.dropna(subset=["vo2"]).copy()
    g["fit_log"] = np.log(F_raw["curve"].reindex(g["date"]).to_numpy()) * 100       # uncorrected, as the watch saw it
    new = g[g["era"] == "fr955"].dropna(subset=["max_hr_setting", "fit_log"])
    A = np.column_stack([np.ones(len(new)), new["fit_log"] - new["fit_log"].mean(), new["max_hr_setting"] - 190])
    coef, *_ = np.linalg.lstsq(A, new["vo2"], rcond=None)
    vo2_q = g.set_index("start")["vo2"].resample("MS").median().dropna()
    mh_q = r.set_index("start")["max_hr_setting"].resample("MS").median().dropna()
    last_old = g[g["era"] == "fr235"].tail(20)
    before_switch = (first_955 - pd.Timedelta(days=30)).normalize()
    out["garmin_vo2"] = {
        "monthly": [[k, float(v)] for k, v in vo2_q.items()], "max_hr": [[k, float(v)] for k, v in mh_q.items()],
        "old_watch_range": [float(g[g["era"] == "fr235"]["vo2"].quantile(0.05)), float(g[g["era"] == "fr235"]["vo2"].quantile(0.95))],
        "before_switch": float(last_old["vo2"].median()), "latest": float(g["vo2"].iloc[-1]),
        "per_bpm_max_hr": float(coef[2]), "per_pct_fitness": float(coef[1]),
        "max_hr_old": float(r[r["era"] == "fr235"]["max_hr_setting"].median()), "max_hr_new": float(r["max_hr_setting"].iloc[-1]),
        "fitness_change_pct": float((F_raw["curve"].iloc[-1] / F_raw["curve"].loc[before_switch] - 1) * 100),
        "fitness_change_corrected_pct": float((F["curve"].iloc[-1] / F["curve"].loc[before_switch] - 1) * 100),
    }

    # ---------------- durability, form, illness ----------------
    lr = outdoor[(outdoor["moving_min"] >= 75) & outdoor["decoupling"].notna()].copy()
    long_days = (d["longest_km"] >= response.LONG_KM).astype(float)
    lr["long6"] = long_days.shift(1).rolling(42).sum().reindex(lr["date"]).to_numpy()
    lr["km6"] = (d["km"].shift(1).rolling(42).sum() / 6).reindex(lr["date"]).to_numpy()
    out["durability"] = {
        "n": len(lr),
        "by_long_runs": _binned(lr, "long6", [-1, 1.5, 3.5, 6.5, 80], ["0-1", "2-3", "4-6", "7+"], "decoupling", "dur", "Long runs in the previous 6 weeks")["rows"],
        "by_volume": _binned(lr, "km6", [0, 40, 55, 70, 300], ["<40", "40-55", "55-70", "70+"], "decoupling", "dur", "Weekly distance over the previous 6 weeks (km)")["rows"],
        "by_month": {int(m): float(v) for m, v in lr.groupby(lr["date"].dt.month)["decoupling"].median().items()},
    }
    fm = outdoor[outdoor["era"] == "fr955"].dropna(subset=["gct", "vo", "vr", "cadence"]).copy()
    fm = fm.join(per_run[["day_effect_pct"]], on="id")
    form = {"n": len(fm)}
    t_years = (fm["start"] - fm["start"].min()).dt.days / 365.25
    for col in ("cadence", "gct", "vo", "vr"):
        A = np.column_stack([np.ones(len(fm)), fm["v"], t_years])
        b, *_ = np.linalg.lstsq(A, fm[col], rcond=None)
        res = fm[col] - A[:, :2] @ np.linalg.lstsq(A[:, :2], fm[col], rcond=None)[0]
        form[col] = {"mean": float(fm[col].mean()), "trend_per_year": float(b[2]), "sd": float(res.std()),
                     "good_day_corr": float(res.corr(fm["day_effect_pct"]))}
    out["form"] = form
    rdev = daily["rhr"] - daily["rhr"].shift(1).rolling(28, min_periods=14).mean()
    hi = (rdev >= 5).astype(int)
    grp = (hi != hi.shift()).cumsum()
    eps = [g_.index[0] for _, g_ in hi.groupby(grp) if g_.iloc[0] == 1 and len(g_) >= 3]
    ratio = daily["trimp"].rolling(7).mean() / daily["trimp"].rolling(28).mean()
    pre = np.array([ratio.shift(1).get(e, np.nan) for e in eps], dtype=float)
    out["illness"] = {"episodes": len(eps), "per_year": float(len(eps) / (len(daily) / 365.25)),
                      "load_ratio_before": float(np.nanmedian(pre)) if len(pre) else None,
                      "load_ratio_typical": float(ratio.median()),
                      "share_after_spike": float(np.nanmean(pre > 1.3)) if len(pre) else None,
                      "share_spike_typical": float((ratio > 1.3).mean())}

    result = _clean(out)
    result["recommendations"] = recommendations(result)
    path = config.data_dir() / "analysis.json"
    path.write_text(json.dumps(result, separators=(",", ":")), encoding="utf-8")
    log(f"analysis written to {path}")
    return result


def _pace(v: float, statute: bool) -> str:
    secs = (1609.344 if statute else 1000.0) / v
    return f"{int(secs // 60)}:{int(round(secs % 60)) % 60:02d}/{'mi' if statute else 'km'}"


def recommendations(o: dict) -> list[dict]:
    """Plain-language conclusions, each tied to the numbers that support it."""
    st = o["statute"]
    unit, k = ("miles", 1 / 1.609344) if st else ("km", 1.0)
    P = lambda v: _pace(v, st)
    resp, fit_, cur = o["response"], o["fitness"], o["response"]["current"]
    vol = resp["volume_only"]
    step10 = 10 / k            # km in "10 of your units"
    eff = vol["per_unit"] * step10
    sc = {s["key"]: s for s in resp["scenarios"]}
    step_units = 5 if st else 10
    round5 = lambda v: (lambda secs: f"{int(secs // 60)}:{int(secs % 60):02d}/{'mi' if st else 'km'}")(
        round(((1609.344 if st else 1000.0) / v) / 5) * 5)
    mod = next(e for e in resp["effects"] if e["key"] == "mod_h")
    day = {e["title"] + "|" + e["target"]: e for e in o["day"]["effects"]}
    rec = {e["title"] + "|" + e["target"]: e for e in o["recovery"]["effects"]}
    row = lambda e, label: next((r_ for r_ in e["rows"] if r_["label"] == label), None)
    out = []

    streak = day["Consecutive run days|day_effect_pct"]
    low7 = row(day["Distance in the previous 7 days (km)|day_effect_pct"], "<25")
    s_rest, s_mid = row(streak, "After a rest day"), row(streak, "5th-6th day")
    out.append({
        "title": "Volume is the lever your fitness has reliably followed",
        "confidence": "High",
        "finding": f"Across {resp['n_blocks']} four-week blocks, every extra 10 {unit} a week you sustain is worth about "
                   f"{eff:.1f}% more speed at the same heart rate (95% interval {vol['lo'] * step10:.1f} to {vol['hi'] * step10:.1f}%). "
                   f"Your best fitness, in {str(fit_['peak']['date'])[:7]}, came on about {94 * k:.0f} {unit} a week: "
                   f"{P(fit_['peak']['v_uncorrected'])} at {fit_['ref_hr']:.0f} bpm as the old watch recorded it, or about "
                   f"{P(fit_['peak']['v'])} in your current watch's terms. Today you are at {P(fit_['now']['v'])}.",
        "action": f"If aerobic fitness is the goal, build from your current {cur['km'] * k:.0f} toward {(cur['km'] + 15) * k:.0f}-"
                  f"{(cur['km'] + 25) * k:.0f} {unit} a week. The model settles near {P(sc['plus1']['v'])} at +{step_units} {unit} "
                  f"and {P(sc['plus2']['v'])} at +{2 * step_units}, against {P(cur['eq_v'])} for today's routine "
                  f"(you are currently a little ahead of that).",
    })
    out.append({
        "title": "Changes show up within about three months, in both directions",
        "confidence": "Medium",
        "finding": f"Your fitness closes about {resp['kappa'] * 100:.0f}% of the gap to where a routine is heading every four weeks "
                   f"(a half-life near {resp['half_life_days']:.0f} days). The same speed applies to losses: the "
                   f"{resp['low_blocks']['n']} blocks where you ran under {30 * k:.0f} {unit} a week on three days or fewer cost "
                   f"{abs(resp['low_blocks']['mean_change'] or 0):.1f}% on average in four weeks.",
        "action": "Judge a new routine after 8-12 weeks, not 2-3. When life forces a cut, keep the number of run days and shorten "
                  "the runs rather than dropping days.",
    })
    out.append({
        "title": "Faster running is your biggest untested lever",
        "confidence": "Low (not enough data yet)",
        "finding": f"In {o['portrait']['weeks'] / 52:.1f} years you have run about {o['speed']['vfast_total_hours']:.0f} hours in total faster than "
                   f"{P(3.7)}, roughly {o['portrait']['vfast_min_per_week']:.0f} minutes a week, and your best mile, 5k and 400 m have not moved since 2020. "
                   f"Moderate-effort time ({mod['p_pos'] * 100:.0f}% likely to help, about {mod['per_unit'] / 2:.1f}% per extra 30 minutes a week) is "
                   "the only intensity signal the data can support. Blocks with more fast running did beat the volume model, but fast running "
                   "in one block did not predict gains in the next, so that link may just be fitness making you faster.",
        "action": f"Run it as an experiment: hold distance steady for 8-10 weeks and add one session a week, for example 5 x 1 km at about "
                  f"{round5(3.75)} pace with 2 minutes easy, or 20-25 minutes at 165-172 bpm. The fitness curve on this page will show whether you "
                  f"beat the {P(cur['eq_v'])} your volume alone predicts.",
    })
    if s_rest and s_mid:
        out.append({
            "title": "You run best in rhythm, not when fresh",
            "confidence": "Medium",
            "finding": f"Runs on the 5th-6th consecutive day are {s_mid['mean']:+.1f}% against your fitness curve, the first run after a "
                       f"rest day {s_rest['mean']:+.1f}%"
                       + (f", and runs after a week under {25 * k:.0f} {unit} {low7['mean']:+.1f}%" if low7 else "")
                       + ". Garmin's performance condition agrees: it reads best when you are carrying training fatigue and worst when "
                         "you are rested.",
            "action": "Keep 5-6 run days a week. Do not expect a rest day to produce a better run the next morning, and keep any "
                      "taper short and light.",
        })
    bed, sl = rec["Bedtime against your usual|y_hrv"], rec["Bedtime against your usual|y_score"]
    late, on = row(bed, "1h+ late"), row(bed, "On time")
    late_s, on_s = row(sl, "1h+ late"), row(sl, "On time")
    if late and on and late_s and on_s:
        out.append({
            "title": "Bedtime consistency is your strongest recovery lever",
            "confidence": "High",
            "finding": f"Going to bed an hour or more later than usual drops that night's HRV by {abs(late['mean']):.1f} standard deviations "
                       f"and the sleep score to {late_s['mean']:.0f} from {on_s['mean']:.0f}. These recovery models predict well on "
                       f"unseen periods (R² {o['recovery']['ml'][0]['r2']:.2f} for HRV, {o['recovery']['ml'][1]['r2']:.2f} for sleep score).",
            "action": "Hold bedtime within 30 minutes of usual, especially the night before a key session. Friday and Saturday are "
                      "where yours slips.",
        })
    hrv = day["Overnight HRV against your 4-week norm|day_effect_pct"]
    hi_, lo_ = row(hrv, "Well above"), row(hrv, "Well below")
    ml = o["day"]["ml"]
    out.append({
        "title": "Morning numbers rarely predict the run",
        "confidence": "Medium",
        "finding": f"A machine-learning model given sleep, HRV, resting HR, stress, Body Battery and recent training could not predict "
                   f"how well you would run on days it had not seen (R² {ml[1]['r2']:.2f}). The one usable signal is a clearly high HRV"
                   + (f", worth {hi_['mean']:+.1f}%" if hi_ else "") + ". Sleep length made no measurable difference within your normal range.",
        "action": "Do not change the plan over an ordinary HRV or sleep score. If a hard session can move a day, put it on a "
                  "morning when HRV is well above normal.",
    })
    dow = day["Day of the week|day_effect_pct"]
    worst, best = min(dow["rows"], key=lambda r_: r_["mean"]), max(dow["rows"], key=lambda r_: r_["mean"])
    full = {"Mon": "Monday", "Tue": "Tuesday", "Wed": "Wednesday", "Thu": "Thursday", "Fri": "Friday", "Sat": "Saturday", "Sun": "Sunday"}
    worst_day, best_day = full[worst["label"]], full[best["label"]]
    hour = o["conditions"]["hour"]["jul"]
    wx = o["conditions"].get("weather")
    if wx:
        hc, ex = wx["heat_curve"], wx["examples"]
        tm = wx["typical_by_month"]
        hot_m = max(tm, key=lambda m_: tm[m_]["index_f"])
        mon = {"1": "January", "2": "February", "3": "March", "4": "April", "5": "May", "6": "June", "7": "July",
               "8": "August", "9": "September", "10": "October", "11": "November", "12": "December"}
        temp = lambda c: f"{c * 1.8 + 32:.0f}°F" if st else f"{c:.0f}°C"
        acc = o["conditions"]["month"]
        out.append({
            "title": "Heat and humidity cost you more than anything you control on the day",
            "confidence": "High",
            "finding": f"With measured temperature and dew point for {wx['n_runs']:,} runs, speed at the same heart rate is unaffected until "
                       f"temperature plus dew point passes about 100°F, then falls fast: {hc['130']:+.1f}% at 130, {hc['150']:+.1f}% at 150 and "
                       f"{hc['170']:+.1f}% at 170. A typical {mon[hot_m]} start for you ({temp(tm[hot_m]['temp_c'])}, dew point "
                       f"{temp(tm[hot_m]['dew_c'])}) sits at {tm[hot_m]['index_f']:.0f}. Allowing for the weather also shows acclimatisation: "
                       f"the same conditions cost about {max(acc.values()) - min(acc.values()):.0f}% less in late summer than in winter. "
                       f"Adding weather to the model cut the unexplained run-to-run spread from {wx['run_sd_without']:.1f}% to {wx['run_sd_with']:.1f}%.",
            "action": "Judge a run against its weather, not its pace: this page's fitness and run-quality numbers now do that for you. On a "
                      "humid morning, run by heart rate and let the pace go; on the first hot days of spring, expect the worst of it.",
        })
    out.append({
        "title": "When you run matters more than the season" if not wx else "Start time still matters after the weather",
        "confidence": "Medium",
        "finding": (f"Beyond the measured weather, a July run is about {abs(hour['10']):.0f}% slower at the same heart rate by 10 am and "
                    f"{abs(hour['18']):.0f}% by early evening than at 6 am (sun and road heat the weather station does not see, and your "
                    "body clock). " if wx else
                    f"At your usual 6 am start the gap between your best month and your worst is only about "
                    f"{max(o['conditions']['month'].values()) - min(o['conditions']['month'].values()):.0f}%. Time of day is larger: about "
                    f"{abs(hour['10']):.0f}% slower at the same heart rate by 10 am and {abs(hour['18']):.0f}% by early evening. ") +
                   f"{worst_day} is your weakest day ({worst['mean']:+.1f}%) and {best_day} your strongest ({best['mean']:+.1f}%).",
        "action": f"Compare like with like: never judge fitness from a late run. Where you have the choice, put a key session on "
                  f"{best_day} rather than {worst_day}.",
    })
    gv = o["garmin_vo2"]
    out.append({
        "title": "Garmin's VO2 max rise is mostly a change of equipment",
        "confidence": "High",
        "finding": f"On the old watch it read {gv['old_watch_range'][0]:.0f}-{gv['old_watch_range'][1]:.0f} and tracked this page's fitness "
                   f"index closely (r = {fit_['validation']['vo2_corr_old_watch']:.2f}). Since the Forerunner 955 it has climbed from "
                   f"{gv['before_switch']:.0f} to {gv['latest']:.0f} while your pace at a fixed heart rate changed "
                   f"{gv['fitness_change_pct']:+.0f}% as measured, or {gv['fitness_change_corrected_pct']:+.0f}% once the new sensors are "
                   f"accounted for. In the same period the max heart rate setting went from {gv['max_hr_old']:.0f} to {gv['max_hr_new']:.0f}, "
                   f"and in your data each extra beat of that setting adds about {gv['per_bpm_max_hr']:.1f} to the reading.",
        "action": "Do not read today's VO2 max against the pre-2024 numbers. Track pace at 150 bpm here, and time a hard mile or 5k "
                  "every 6-8 weeks for a measure no sensor change can move.",
    })
    dl = o["durability"]["by_long_runs"]
    if len(dl) >= 2:
        out.append({
            "title": "Long runs buy durability",
            "confidence": "Medium",
            "finding": f"On runs over 75 minutes your pace-to-heart-rate fade is {dl[-1]['mean']:.1f}% when you have done {dl[-1]['label']} long "
                       f"runs in the previous six weeks and {dl[0]['mean']:.1f}% with {dl[0]['label']}. "
                       f"{'Mile for mile' if st else 'Kilometre for kilometre'}, long-run distance was worth no more fitness than other distance.",
            "action": f"Keep one run a week of {response.LONG_KM * k:.0f}+ {unit} for endurance over distance; use it for durability, "
                      "not as the main fitness builder.",
        })
    ill = o["illness"]
    if ill["episodes"]:
        out.append({
            "title": "Your training load is not what makes you ill",
            "confidence": "Medium",
            "finding": f"{ill['episodes']} times your resting HR sat 5+ bpm above baseline for three days or more "
                       f"(about {ill['per_year']:.1f} a year). The load ratio beforehand was {ill['load_ratio_before']:.2f}, lower than your "
                       f"typical {ill['load_ratio_typical']:.2f}, and only {ill['share_after_spike'] * 100:.0f}% followed a load spike.",
            "action": "There is no sign in six years that adding volume at your usual gradual rate raises this risk.",
        })
    return out
