"""Thin client for Garmin's Personal API.

Endpoints and the auth flow follow Garmin's own reference client
(github.com/garmin/connect-personal-api-python). Garmin does not publish rate
limits for the personal tier, so this client is deliberately polite: it spaces
requests out and backs off on 429/5xx instead of hammering.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
from typing import Any

import requests

from . import config


class ApiError(Exception):
    def __init__(self, status: int, url: str, body: str = "") -> None:
        super().__init__(f"HTTP {status} for {url}: {body[:300]}")
        self.status = status
        self.url = url
        self.body = body


class RateLimited(ApiError):
    """Raised when the API keeps answering 429 after backing off."""


def _jwt_exp(token: str) -> float:
    payload = token.split(".")[1]
    decoded = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
    return float(json.loads(decoded)["exp"])


class GarminClient:
    def __init__(self, api_key: str, *, min_interval: float | None = None,
                 timeout: float = 45.0) -> None:
        self._key = api_key.strip()
        self._session = requests.Session()
        self._timeout = timeout
        self._min_interval = config.MIN_INTERVAL if min_interval is None else min_interval
        self._last_request = 0.0
        self._token: str | None = None
        self.request_count = 0

    # ---- auth -----------------------------------------------------------
    def _fingerprint(self) -> str:
        return hashlib.sha256(f"{config.BASE_URL}\0{self._key}".encode()).hexdigest()

    def _load_cached_token(self) -> str | None:
        try:
            cache = json.loads(config.token_cache_path().read_text(encoding="utf-8"))
            if cache["fingerprint"] == self._fingerprint() and cache["expires_at"] - time.time() > 3600:
                return cache["access_token"]
        except (OSError, KeyError, ValueError, TypeError):
            pass
        return None

    def _fetch_token(self) -> str:
        url = config.BASE_URL + config.TOKEN_PATH
        # A server error here is usually brief; retry twice, gently. A refused key (4xx) is not retried.
        for pause in (5, 15, None):
            try:
                resp = self._session.post(
                    url,
                    headers={"Accept": "*/*", "Authorization": f"ApiKey {self._key}"},
                    timeout=self._timeout,
                )
            except requests.RequestException:
                if pause is None:
                    raise
                time.sleep(pause)
                continue
            if resp.status_code < 500 or pause is None:
                break
            time.sleep(pause)
        if not resp.ok:
            raise ApiError(resp.status_code, url, resp.text)
        token = resp.text.strip()
        config.token_cache_path().write_text(
            json.dumps(
                {
                    "fingerprint": self._fingerprint(),
                    "access_token": token,
                    "expires_at": _jwt_exp(token),
                }
            ),
            encoding="utf-8",
        )
        return token

    def token(self, *, force: bool = False) -> str:
        if force:
            self._token = self._fetch_token()
        elif self._token is None:
            self._token = self._load_cached_token() or self._fetch_token()
        return self._token

    def token_scopes(self) -> Any:
        """Scopes claimed by the bearer token (for diagnostics only)."""
        payload = self.token().split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return claims.get("scope") or claims.get("scopes") or claims.get("scp")

    # ---- requests -------------------------------------------------------
    def _request(self, path: str, params: dict | None, accept: str) -> requests.Response | None:
        url = config.BASE_URL + path
        refreshed = False
        delay = 5.0
        for attempt in range(6):
            wait = self._min_interval - (time.monotonic() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()
            self.request_count += 1
            try:
                resp = self._session.get(
                    url,
                    params=params,
                    headers={"Accept": accept, "Authorization": f"Bearer {self.token()}"},
                    timeout=self._timeout,
                )
            except requests.RequestException:
                if attempt == 5:
                    raise
                time.sleep(delay)
                delay = min(delay * 2, 120)
                continue

            if resp.status_code == 401 and not refreshed:
                refreshed = True
                self.token(force=True)
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                retry_after = resp.headers.get("Retry-After", "")
                pause = float(retry_after) if retry_after.isdigit() else delay
                if attempt == 5 or pause > 900:
                    if resp.status_code == 429:
                        raise RateLimited(resp.status_code, url, resp.text)
                    raise ApiError(resp.status_code, url, resp.text)
                time.sleep(pause)
                delay = min(delay * 2, 120)
                continue
            if resp.status_code in (204, 404):
                return None
            if not resp.ok:
                raise ApiError(resp.status_code, url, resp.text)
            return resp
        return None

    def get(self, path: str, params: dict | None = None) -> Any:
        """GET JSON. Returns None for 204/404 or an empty body."""
        resp = self._request(path, params, "application/json")
        if resp is None or not resp.content:
            return None
        return resp.json()

    def get_bytes(self, path: str) -> bytes | None:
        resp = self._request(
            path, None, "application/zip, application/x-zip-compressed, application/octet-stream"
        )
        return resp.content if resp is not None and resp.content else None
