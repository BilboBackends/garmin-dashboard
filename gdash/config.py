"""Paths and constants.

Health data and credentials are kept OUTSIDE the project folder on purpose:
the project lives in OneDrive, and neither an API key nor a SQLite file that
is being written to belongs in a cloud-synced directory.
"""

from __future__ import annotations

import os
from pathlib import Path

BASE_URL = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
KEY_ENV_VAR = "GARMIN_PERSONAL_API_KEY"
# Same default location Garmin's own client uses, so one key file serves both.
KEY_FILE = Path.home() / ".config" / "garmin" / "connect-personal-api-key"
# Minimum gap between API requests, in seconds. Garmin publishes no rate limit.
MIN_INTERVAL = float(os.environ.get("GDASH_MIN_INTERVAL", "0.4"))

PROJECT_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_DIR / "web"


def data_dir() -> Path:
    override = os.environ.get("GDASH_DATA_DIR")
    if override:
        path = Path(override).expanduser()
    else:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
        path = Path(base) / "GarminDash"
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path(demo: bool = False) -> Path:
    return data_dir() / ("demo.db" if demo else "garmin.db")


def fit_dir() -> Path:
    path = data_dir() / "fit"
    path.mkdir(parents=True, exist_ok=True)
    return path


def token_cache_path() -> Path:
    return data_dir() / "bearer-token.json"


def read_api_key() -> str | None:
    key = os.environ.get(KEY_ENV_VAR, "").strip()
    if key:
        return key
    try:
        # utf-8-sig: Notepad may add an invisible marker at the start of the file.
        key = KEY_FILE.read_text(encoding="utf-8-sig").strip()
    except (FileNotFoundError, PermissionError):
        return None
    return key or None
