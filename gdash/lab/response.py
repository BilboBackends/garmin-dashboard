"""How fitness responds to training: a partial-adjustment (equilibrium) model.

History is cut into consecutive blocks (default 28 days). Each training
pattern is assumed to have an equilibrium fitness it would lead to if held
forever; in every block, fitness closes a fixed fraction (kappa) of the gap
between where it was and that equilibrium:

    F[b] - F[b-1] = kappa * (a + sum_j beta_j * X[b, j] - F[b-1]) + noise

It is the discrete form of the classic impulse-response idea and has two
useful properties for one person's data: starting fitness is controlled for
(so a fit runner is not credited with whatever they happen to be doing), and
beta_j reads directly as "percent fitness per unit of training, sustained".

This is observational. The blocks are a few dozen natural experiments, not a
trial, so intervals are wide and reported as such.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

LONG_KM = 15.5  # a "long run" for this athlete: the 10-mile route and beyond


def daily_inputs(runs: pd.DataFrame, daily: pd.DataFrame) -> pd.DataFrame:
    r = runs[runs["run"]]
    d = daily.copy()
    d["long_km"] = r.assign(x=np.where(r["dist_km"] >= LONG_KM, r["dist_km"], 0.0)).groupby("date")["x"].sum().reindex(d.index).fillna(0.0)
    d["short_km"] = d["km"] - d["long_km"]
    d["long_runs"] = (d["longest_km"] >= LONG_KM).astype(float)
    d["run_days"] = (d["n_runs"] > 0).astype(float)
    d["easy_h"], d["mod_h"], d["hard_h"] = d["easy_min"] / 60, d["mod_min"] / 60, d["hard_min"] / 60
    d["modhard_h"] = d["mod_h"] + d["hard_h"]
    return d


def make_blocks(d: pd.DataFrame, per_run: pd.DataFrame, length: int = 28, min_runs: int = 5,
                offset: int = 0) -> pd.DataFrame:
    start = d.index.min() + pd.Timedelta(days=offset)
    dd = d[d.index >= start]
    b = (dd.index - start).days // length
    cols = ["km", "long_km", "short_km", "long_runs", "run_days", "easy_h", "mod_h", "hard_h", "modhard_h",
            "bout_min", "strides", "trimp"]
    X = dd.groupby(b)[cols].mean() * 7.0  # per-week units
    X["days"] = dd.groupby(b).size()
    X["start"] = pd.Series(dd.index, index=b).groupby(level=0).min()
    pr = per_run[per_run["start"] >= start]
    pb = (pr["start"].dt.normalize() - start).dt.days // length
    Y = pr.groupby(pb).agg(F=("log_v_adj", "mean"), n=("log_v_adj", "count"), era955=("era955", "mean"))
    out = X.join(Y)
    out = out[(out["days"] == length) & (out["n"] >= min_runs)].copy()
    out["F"] *= 100.0
    out["F_prev"] = out["F"].shift(1)
    out["dF"] = out["F"] - out["F_prev"]
    out["contig"] = out.index.to_series().diff() == 1
    return out


def _design(B: pd.DataFrame, cols: list[str], mu, sd, f_mean, era: bool) -> np.ndarray:
    parts = [np.ones(len(B)), (B[cols].to_numpy() - mu) / sd, B["F_prev"].to_numpy() - f_mean]
    if era:
        parts.insert(2, (B["era955"].to_numpy() > 0.5).astype(float))
    return np.column_stack(parts)


def fit(B: pd.DataFrame, cols: list[str], ridge: float = 1.0, era: bool = False) -> dict:
    B = B[B["contig"]].dropna(subset=["dF"])
    X = B[cols].to_numpy()
    mu, sd = X.mean(0), X.std(0)
    sd[sd == 0] = 1.0
    f_mean = float(B["F_prev"].mean())
    Z = _design(B, cols, mu, sd, f_mean, era)
    y = B["dF"].to_numpy()
    P = np.eye(Z.shape[1]) * ridge
    P[0, 0] = 0.0
    beta = np.linalg.solve(Z.T @ Z + P, Z.T @ y)
    kappa = float(-beta[-1])
    k = len(cols)
    return {"cols": cols, "beta": beta, "mu": mu, "sd": sd, "f_mean": f_mean, "kappa": kappa, "era": era,
            "eq_per_unit": beta[1:1 + k] / sd / kappa if kappa > 0 else np.full(k, np.nan),
            "intercept_eq": f_mean + beta[0] / kappa if kappa > 0 else np.nan,
            "era_eq": (beta[1 + k] / kappa if era and kappa > 0 else 0.0), "n": len(B)}


def predict_change(model: dict, B: pd.DataFrame) -> np.ndarray:
    return _design(B, model["cols"], model["mu"], model["sd"], model["f_mean"], model["era"]) @ model["beta"]


def equilibrium(model: dict, plan: dict[str, float], era955: bool = True) -> float:
    """Fitness (log-percent units) the plan converges to if held indefinitely."""
    x = np.array([plan[c] for c in model["cols"]])
    return float(model["intercept_eq"] + np.sum(model["eq_per_unit"] * (x - model["mu"]))
                 + (model["era_eq"] if era955 else 0.0))


def r2(y: np.ndarray, pred: np.ndarray) -> float:
    return float(1 - np.sum((y - pred) ** 2) / np.sum((y - y.mean()) ** 2))


def cross_validate(B: pd.DataFrame, cols: list[str], ridge: float = 1.0, era: bool = False, folds: int = 5) -> float:
    B = B[B["contig"]].dropna(subset=["dF"])
    fold = np.floor(np.arange(len(B)) / len(B) * folds).astype(int)
    pred = np.zeros(len(B))
    for f in range(folds):
        m = fit(B[fold != f], cols, ridge, era)
        pred[fold == f] = predict_change(m, B[fold == f])
    return r2(B["dF"].to_numpy(), pred)


def bootstrap(B: pd.DataFrame, cols: list[str], ridge: float = 1.0, era: bool = False, n: int = 2000,
              seed: int = 0) -> dict:
    B = B[B["contig"]].dropna(subset=["dF"])
    rng = np.random.default_rng(seed)
    eq, kap = [], []
    for _ in range(n):
        m = fit(B.iloc[rng.integers(0, len(B), len(B))].assign(contig=True), cols, ridge, era)
        if m["kappa"] > 0.03:
            eq.append(m["eq_per_unit"])
            kap.append(m["kappa"])
    eq, kap = np.array(eq), np.array(kap)
    return {"eq_lo": np.percentile(eq, 2.5, axis=0), "eq_hi": np.percentile(eq, 97.5, axis=0),
            "p_pos": (eq > 0).mean(axis=0), "kappa_lo": float(np.percentile(kap, 2.5)),
            "kappa_hi": float(np.percentile(kap, 97.5)), "draws": eq, "kappa_draws": kap}


def simulate(model: dict, B: pd.DataFrame, f0: float | None = None) -> np.ndarray:
    """Run the model forward from the first block using training only (no peeking at later fitness)."""
    sim = []
    prev = float(B["F_prev"].iloc[0]) if f0 is None else f0
    if np.isnan(prev):
        prev = float(B["F"].iloc[0])
    for i in range(len(B)):
        row = B.iloc[[i]].copy()
        row["F_prev"] = prev
        prev = prev + float(predict_change(model, row)[0])
        sim.append(prev)
    return np.array(sim)


def half_life_days(kappa: float, length: int) -> float:
    return float(np.log(2) / -np.log(max(1 - kappa, 1e-6)) * length)
