"""Decode a Garmin activity download (ZIP containing a FIT file) into streams."""

from __future__ import annotations

import io
import zipfile
from typing import Any

from garmin_fit_sdk import Decoder, Stream

SEMICIRCLE = 180.0 / 2**31
STREAM_KEYS = ("t", "d", "hr", "v", "cad", "alt", "lat", "lon", "pw", "gct", "vo", "vr", "sl", "temp")


class FitError(Exception):
    pass


def fit_bytes_from_download(content: bytes) -> bytes:
    """The download endpoint returns a ZIP; tolerate a bare FIT file too."""
    if content[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = [n for n in archive.namelist() if n.lower().endswith(".fit")]
            if not names:
                raise FitError(f"no .fit file in archive (found: {archive.namelist()[:5]})")
            return archive.read(names[0])
    return content


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def parse(content: bytes) -> dict:
    """Return {'sport', 'start', 'session', 'laps', 'streams'} from a FIT download."""
    data = fit_bytes_from_download(content)
    decoder = Decoder(Stream.from_byte_array(bytearray(data)))
    if not decoder.is_fit():
        raise FitError("not a FIT file")
    messages, errors = decoder.read(enable_crc_check=False)
    records = messages.get("record_mesgs") or []
    sessions = messages.get("session_mesgs") or []
    if not records and errors:
        raise FitError(f"decode failed: {errors[0]}")

    session = sessions[0] if sessions else {}
    sport = str(session.get("sport") or "").lower()
    is_run = "run" in sport or "walk" in sport or "hik" in sport

    streams: dict[str, list] = {k: [] for k in STREAM_KEYS}
    t0 = None
    for rec in records:
        ts = rec.get("timestamp")
        if ts is None:
            continue
        if t0 is None:
            t0 = ts
        streams["t"].append((ts - t0).total_seconds())
        streams["d"].append(_num(rec.get("distance")))
        streams["hr"].append(_num(rec.get("heart_rate")))
        speed = rec.get("enhanced_speed")
        streams["v"].append(_num(speed if speed is not None else rec.get("speed")))
        cad = _num(rec.get("cadence"))
        if cad is not None:
            cad += _num(rec.get("fractional_cadence")) or 0.0
            if is_run:
                cad *= 2  # FIT stores one-foot strides/min for running
        streams["cad"].append(cad)
        alt = rec.get("enhanced_altitude")
        streams["alt"].append(_num(alt if alt is not None else rec.get("altitude")))
        lat, lon = _num(rec.get("position_lat")), _num(rec.get("position_long"))
        streams["lat"].append(lat * SEMICIRCLE if lat is not None else None)
        streams["lon"].append(lon * SEMICIRCLE if lon is not None else None)
        streams["pw"].append(_num(rec.get("power")))
        streams["gct"].append(_num(rec.get("stance_time")))
        streams["vo"].append(_num(rec.get("vertical_oscillation")))
        streams["vr"].append(_num(rec.get("vertical_ratio")))
        step = _num(rec.get("step_length"))
        streams["sl"].append(step / 1000.0 if step is not None else None)
        streams["temp"].append(_num(rec.get("temperature")))

    laps = []
    for lap in messages.get("lap_mesgs") or []:
        speed = lap.get("enhanced_avg_speed")
        cad = _num(lap.get("avg_cadence"))
        if cad is not None:
            cad += _num(lap.get("avg_fractional_cadence")) or 0.0
            if is_run:
                cad *= 2
        laps.append(
            {
                "dist": _num(lap.get("total_distance")),
                "time": _num(lap.get("total_timer_time")),
                "hr": _num(lap.get("avg_heart_rate")),
                "max_hr": _num(lap.get("max_heart_rate")),
                "v": _num(speed if speed is not None else lap.get("avg_speed")),
                "cad": cad,
                "ascent": _num(lap.get("total_ascent")),
                "trigger": str(lap.get("lap_trigger") or ""),
                "intensity": str(lap.get("intensity") or ""),
            }
        )

    keep = (
        "total_distance", "total_timer_time", "total_elapsed_time", "avg_heart_rate",
        "max_heart_rate", "total_ascent", "total_descent", "total_calories",
        "total_training_effect", "total_anaerobic_training_effect", "avg_temperature",
        "training_load_peak", "avg_power", "normalized_power", "avg_vertical_oscillation",
        "avg_stance_time", "avg_vertical_ratio", "avg_step_length", "avg_stance_time_balance",
        "sub_sport",
    )
    slim = {}
    for key in keep:
        value = session.get(key)
        if isinstance(value, (int, float, str)) and not isinstance(value, bool):
            slim[key] = value
    start = session.get("start_time") or t0
    return {
        "sport": sport,
        "start": start.isoformat() if start is not None else None,
        "session": slim,
        "laps": laps,
        "streams": streams,
    }
