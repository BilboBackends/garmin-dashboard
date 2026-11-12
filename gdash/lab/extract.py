"""Second-pass feature extraction from the stored activity files.

The first pass (runmetrics) computes what the dashboard charts need. This pass
pulls everything useful for the training-response study:

* Garmin/Firstbeat values the watch writes into each file in undocumented
  messages (VO2 max estimate, performance condition, stamina, Body Battery at
  run time, sweat loss, the athlete's own RPE/feel rating). Field meanings were
  worked out from this account's files and checked against known values
  (e.g. message 140 field 3 / 65536 equals the documented training_load_peak).
* Pace-band time, steady pace/heart-rate segments, and work-bout structure
  computed from the samples.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import zlib
from pathlib import Path

import numpy as np
from garmin_fit_sdk import Decoder, Stream

from .. import config, fit
from ..store import Store

VERSION = 3
FIXED = 65536.0
# Speed bands in m/s; upper edges. 2.5 m/s = 6:40/km, 4.0 m/s = 4:10/km.
BAND_EDGES = [2.2, 2.5, 2.8, 3.1, 3.4, 3.7, 4.0, 4.5]

SCHEMA = """
CREATE TABLE IF NOT EXISTS lab_features (
    id      INTEGER PRIMARY KEY,
    version INTEGER NOT NULL,
    data    BLOB NOT NULL
);
"""


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _col(records: list[dict], key, default=np.nan) -> np.ndarray:
    return np.array([_num(r.get(key)) if _num(r.get(key)) is not None else default for r in records], dtype=float)


def _smooth(x: np.ndarray, window: int) -> np.ndarray:
    if len(x) < window:
        return x
    kernel = np.ones(window) / window
    pad = window // 2
    padded = np.pad(x, (pad, window - 1 - pad), mode="edge")
    return np.convolve(padded, kernel, mode="valid")


def _runs_of(mask: np.ndarray) -> list[tuple[int, int]]:
    """(start, end) index pairs of consecutive True runs."""
    if not mask.any():
        return []
    edges = np.diff(np.concatenate(([0], mask.astype(int), [0])))
    return list(zip(np.where(edges == 1)[0], np.where(edges == -1)[0]))


def extract_bytes(content: bytes) -> dict:
    data = fit.fit_bytes_from_download(content)
    msgs, _ = Decoder(Stream.from_byte_array(bytearray(data))).read(enable_crc_check=False)
    out: dict = {}
    fid = (msgs.get("file_id_mesgs") or [{}])[0]
    out["product"] = str(fid.get("garmin_product") or fid.get("product") or "")
    sess = (msgs.get("session_mesgs") or [{}])[0]
    out["sport"] = str(sess.get("sport") or "")
    out["sub_sport"] = str(sess.get("sub_sport") or "")
    out["strap_paired"] = any("HRM" in str(m.get(2, "")) for m in msgs.get("147", []))

    # ---- Firstbeat summary (message 140) ----
    m140 = [m for m in msgs.get("140", []) if _num(m.get(7))]
    if m140:
        m = m140[-1]
        out["vo2_b"] = round(m[7] * 3.5 / FIXED, 2)                    # base estimate
        shown = _num(m.get(27)) or _num(m.get(28))
        out["vo2"] = round((shown or m[7]) * 3.5 / FIXED, 2)           # the value the watch displays
        if _num(m.get(9)) is not None:
            out["recovery_min"] = m[9]
        if _num(m.get(3)):
            out["load_peak"] = round(m[3] / FIXED, 1)
        if _num(m.get(5)):
            out["peak_met_vo2"] = round(m[5] * 3.5 / FIXED, 1)
    # ---- profile at the time of the run (message 79) ----
    m79 = (msgs.get("79") or [{}])[0]
    if _num(m79.get(0)):
        out["vo2_profile"] = round(m79[0] * 3.5 / 1024.0, 2)
    for key, name, scale in ((3, "weight_kg", 0.1), (6, "max_hr_setting", 1), (11, "lthr_setting", 1),
                             (12, "thr_power_setting", 1), (1, "age", 1), (15, "m79_f15", 1), (38, "m79_f38", 1),
                             (9, "m79_f9", 1), (10, "m79_f10", 1), (34, "m79_f34", 1), (27, "m79_f27", 1)):
        if _num(m79.get(key)) is not None:
            out[name] = round(m79[key] * scale, 1)
    m499 = (msgs.get("499") or [{}])[0]
    for key in (0, 1, 2, 3):
        if _num(m499.get(key)) is not None:
            out[f"m499_f{key}"] = m499[key]

    # ---- session-level ----
    for key, name, scale in (("workout_rpe", "rpe", 0.1), ("workout_feel", "feel", 1.0),
                             ("total_training_effect", "te_aerobic", 1.0),
                             ("total_anaerobic_training_effect", "te_anaerobic", 1.0),
                             (178, "sweat_ml", 1.0), (205, "stamina_start", 1.0), (206, "stamina_end", 1.0),
                             (207, "stamina_min", 1.0), (188, "label_code", 1.0),
                             ("total_calories", "kcal", 1.0), ("total_timer_time", "timer_s", 1.0),
                             ("total_distance", "dist_m", 1.0)):
        if _num(sess.get(key)) is not None:
            out[name] = round(sess[key] * scale, 2)
    laps = msgs.get("lap_mesgs") or []
    out["n_laps"] = len(laps)
    out["manual_laps"] = sum(1 for l in laps if str(l.get("lap_trigger")) == "manual")

    # ---- streams ----
    rec = [r for r in (msgs.get("record_mesgs") or []) if r.get("timestamp") is not None]
    if len(rec) < 30:
        return out
    t0 = rec[0]["timestamp"]
    t = np.array([(r["timestamp"] - t0).total_seconds() for r in rec])
    out["start_utc"] = t0.isoformat()
    dist = _col(rec, "distance")
    speed = np.where(np.isnan(_col(rec, "enhanced_speed")), _col(rec, "speed"), _col(rec, "enhanced_speed"))
    hr = _col(rec, "heart_rate")
    power = _col(rec, "power")
    cad = (_col(rec, "cadence") + np.nan_to_num(_col(rec, "fractional_cadence"))) * 2
    out["record_interval"] = round(float(np.median(np.diff(t))), 1)

    # Uniform 1 Hz grid; gaps longer than 12 s are pauses and are dropped.
    if np.isnan(dist).all():
        return out
    ok = ~np.isnan(dist)
    grid = np.arange(0, t[-1] + 1)
    gap_before = np.interp(grid, t[1:], np.diff(t), left=1, right=1)
    live = gap_before <= 12
    d1 = np.interp(grid, t[ok], dist[ok])
    v1 = np.gradient(d1)
    v1[~live] = np.nan

    def to_grid(x):
        good = ~np.isnan(x)
        return np.interp(grid, t[good], x[good]) if good.sum() > 10 else np.full(len(grid), np.nan)

    hr1, pw1, cad1 = to_grid(hr), to_grid(power), to_grid(cad)
    v30 = _smooth(np.nan_to_num(v1, nan=0.0), 30)
    v10 = _smooth(np.nan_to_num(v1, nan=0.0), 10)
    moving = live & (v30 > 1.0)
    if moving.sum() < 300:
        return out
    out["moving_s"] = int(moving.sum())
    med_v = float(np.median(v30[moving]))
    out["median_v"] = round(med_v, 3)

    # time in speed bands
    bands = np.digitize(v30[moving], BAND_EDGES)
    out["band_s"] = [int((bands == i).sum()) for i in range(len(BAND_EDGES) + 1)]

    # steady 3-minute segments after the first 8 minutes: the raw material for pace/HR curves
    segs = []
    for start in range(480, len(grid) - 180, 180):
        sl = slice(start, start + 180)
        if not moving[sl].all() or np.isnan(hr1[sl]).any():
            continue
        vv = v30[sl]
        if vv.std() / vv.mean() > 0.05:
            continue
        seg = [start // 60, round(float(vv.mean()), 3), round(float(hr1[sl].mean()), 1)]
        seg.append(round(float(np.nanmean(pw1[sl])), 0) if not np.isnan(pw1[sl]).all() else None)
        seg.append(round(float(np.nanmean(cad1[sl])), 1) if not np.isnan(cad1[sl]).all() else None)
        segs.append(seg)
    out["segs"] = segs[:60]

    # work bouts: >= 60 s clearly faster than the run's own median pace
    bouts = [(a, b) for a, b in _runs_of(moving & (v30 > med_v * 1.12)) if b - a >= 60]
    out["bout_n"] = len(bouts)
    out["bout_s"] = int(sum(b - a for a, b in bouts))
    if bouts:
        out["bout_v"] = round(float(np.mean([v30[a:b].mean() for a, b in bouts])), 3)
        out["bout_longest_s"] = int(max(b - a for a, b in bouts))
        peaks = [np.nanmax(hr1[a:b]) for a, b in bouts if not np.isnan(hr1[a:b]).all()]
        if peaks:
            out["bout_hr_peak"] = round(float(np.mean(peaks)), 1)
    # strides: 8-45 s surges well above median pace
    out["stride_n"] = sum(1 for a, b in _runs_of(live & (v10 > max(med_v * 1.3, 3.6))) if 8 <= b - a <= 45)
    out["pace_cv"] = round(float(v30[moving].std() / v30[moving].mean()), 4)

    # Garmin live fields (955 era): performance condition, Body Battery, stamina
    pc = _col(rec, 90)
    if (~np.isnan(pc)).sum() > 20:
        valid = pc[~np.isnan(pc)]
        tv = t[~np.isnan(pc)]
        out["pc_first"] = float(valid[0])
        out["pc_first_min"] = round(float(tv[0] / 60), 1)
        early = valid[(tv >= tv[0]) & (tv <= tv[0] + 300)]
        out["pc_early"] = round(float(early.mean()), 2)
        out["pc_end"] = float(valid[-1])
        out["pc_min"] = float(valid.min())
        out["pc_mean"] = round(float(valid.mean()), 2)
    bb = _col(rec, 143)
    if (~np.isnan(bb)).sum() > 5:
        vals = bb[~np.isnan(bb)]
        out["bb_start"], out["bb_end"] = float(vals[0]), float(vals[-1])
    wrist = _col(rec, 136)
    both = ~np.isnan(wrist) & ~np.isnan(hr) & (wrist > 40)
    if both.sum() > 60:
        out["wrist_minus_hr"] = round(float(np.mean(wrist[both] - hr[both])), 2)
        out["wrist_abs_diff"] = round(float(np.mean(np.abs(wrist[both] - hr[both]))), 2)

    # form at the run's typical pace
    for key, name in (("stance_time", "gct"), ("vertical_oscillation", "vo"), ("vertical_ratio", "vr"),
                      ("step_length", "step_mm")):
        x = _col(rec, key)
        if (~np.isnan(x)).sum() > 60:
            out[name] = round(float(np.nanmedian(x)), 1)
    if not np.isnan(pw1[moving]).all():
        out["power"] = round(float(np.nanmean(pw1[moving])), 1)
    if not np.isnan(cad1[moving]).all():
        out["cadence"] = round(float(np.nanmean(cad1[moving][cad1[moving] > 100])), 1) if (cad1[moving] > 100).any() else None
    if not np.isnan(hr1[moving]).all():
        out["hr_mean"] = round(float(np.nanmean(hr1[moving])), 1)
        out["hr_p95"] = round(float(np.nanpercentile(hr1[moving], 95)), 1)
    return out


def _work(path_str: str):
    path = Path(path_str)
    try:
        return int(path.stem), extract_bytes(path.read_bytes()), None
    except Exception as exc:  # keep going; report at the end
        return int(path.stem), None, f"{type(exc).__name__}: {exc}"


def run(log=print, force: bool = False) -> None:
    store = Store(config.db_path())
    store.db.executescript(SCHEMA)
    have = {r[0] for r in store.db.execute("SELECT id FROM lab_features WHERE version=?", (VERSION,))}
    paths = [str(p) for p in config.fit_dir().glob("*.zip") if force or int(p.stem) not in have]
    log(f"extracting features from {len(paths)} files")
    errors = 0
    if paths:
        with mp.Pool(max(2, min(18, mp.cpu_count() - 4))) as pool:
            for n, (aid, data, err) in enumerate(pool.imap_unordered(_work, paths, chunksize=8), start=1):
                if err:
                    errors += 1
                    if errors <= 5:
                        log(f"  {aid}: {err}")
                    continue
                blob = zlib.compress(json.dumps(data, separators=(",", ":")).encode())
                store.db.execute(
                    "INSERT INTO lab_features(id,version,data) VALUES(?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET version=excluded.version, data=excluded.data",
                    (aid, VERSION, blob))
                if n % 200 == 0:
                    store.commit()
                    log(f"  {n}/{len(paths)}")
    store.commit()
    store.close()
    log(f"done ({errors} files failed)")


def load_all(store: Store) -> dict[int, dict]:
    store.db.executescript(SCHEMA)
    return {r[0]: json.loads(zlib.decompress(r[1]))
            for r in store.db.execute("SELECT id, data FROM lab_features")}
