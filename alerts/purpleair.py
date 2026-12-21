"""PurpleAir API client for Shared Skies Alerts.

* `sensors_in_box`: one Get Sensors Data call (the sensor list).
* `history`: Get Sensor History, cached per request in alerts/data/raw/, retried
  with backoff, at most one request per second (the API's documented default
  rate limit), never twice for the same window.
* Points are estimated with PurpleAir's published model (community post
  "API Pricing"): a request costs its endpoint's base cost plus
  rows x (sum of the requested fields' costs). Get Sensor History's base cost
  is 2 points; pm2.5_cf_1_a and pm2.5_cf_1_b cost 1 point per row; `humidity`
  is the average of two channels, which the pricing page prices at 2 points
  (its published example is `temperature`), so quotes give 3 to 4 points per row.

The key is read from PURPLEAIR_API_KEY and sent as the X-API-Key header; it is
never printed or written to disk.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

import requests
import urllib3

from . import config as C

API = "https://api.purpleair.com/v1"
USER_AGENT = "shared-skies-alerts/1.0"
HISTORY_BASE_POINTS = 2
SENSORS_BASE_POINTS = 5
FIELD_POINTS = {"pm2.5_cf_1_a": (1, 1), "pm2.5_cf_1_b": (1, 1), "humidity": (1, 2)}   # (low, high)
MIN_SECONDS_BETWEEN_HISTORY_CALLS = 1.0
RETRY_DELAYS = (2, 4, 8, 16, 32, 64)


class PurpleAirError(RuntimeError):
    pass


class OutOfPoints(PurpleAirError):
    pass


def _key() -> str:
    k = C.env("PURPLEAIR_API_KEY")
    if not k:
        raise PurpleAirError("PURPLEAIR_API_KEY is not set")
    return k


def _get(url: str, params: dict, timeout: float = 60.0) -> requests.Response:
    return requests.get(url, params=params, timeout=timeout,
                        headers={"X-API-Key": _key(), "User-Agent": USER_AGENT})


def _timed_out(e: requests.RequestException) -> bool:
    """True if the request timed out: no connection or no answer within the timeout (a
    requests.Timeout), or an answer whose body stopped arriving for longer than the timeout, which
    requests raises as a ConnectionError holding urllib3's ReadTimeoutError. A refused connection
    or a name that does not resolve is not a timeout."""
    if isinstance(e, requests.Timeout):
        return True
    return any(isinstance(a, urllib3.exceptions.TimeoutError)
               and not isinstance(a, urllib3.exceptions.NewConnectionError) for a in e.args)


def _retrying_get(url: str, params: dict, delays: Iterable[float] = RETRY_DELAYS,
                  timeout: float = 60.0, retry_timeouts: bool = True) -> dict:
    """GET with backoff on 429, 5xx and network errors: one try, then one more after each of
    `delays` seconds, each with this `timeout`. With retry_timeouts=False a request that timed out
    (_timed_out: no answer, or a body that stopped arriving) is not tried again (a server that did
    not answer within the timeout seldom answers the next try sooner, and each try would cost the
    whole timeout again). Raises OutOfPoints on 402, and PurpleAirError on any other 4xx, on a 200
    whose body is not JSON, after a timeout that is not retried, and when the retries run out (the
    message never holds the key)."""
    last = None
    for delay in (0, *delays):
        if delay:
            time.sleep(delay)
        try:
            r = _get(url, params, timeout=timeout)
        except requests.RequestException as e:
            last = f"network error: {type(e).__name__}"
            if not retry_timeouts and _timed_out(e):
                raise PurpleAirError(f"{last}, not retried") from None
            continue
        if r.status_code == 200:
            try:
                return r.json()
            except ValueError:                  # a proxy's or maintenance page, for example
                raise PurpleAirError("HTTP 200 with a body that is not JSON") from None
        if r.status_code == 402:
            raise OutOfPoints("PurpleAir says the account is out of points (HTTP 402)")
        if r.status_code == 429 or r.status_code >= 500:
            last = f"HTTP {r.status_code}"
            continue
        try:
            err = r.json()
            detail = f"{err.get('error')}: {err.get('description')}"
        except ValueError:
            detail = r.text[:200]
        raise PurpleAirError(f"HTTP {r.status_code} {detail}")
    raise PurpleAirError(f"gave up after retries ({last})")


# ── Sensor list ──────────────────────────────────────────────────────────────
SENSOR_LIST_FIELDS = ("latitude", "longitude", "location_type", "model", "date_created", "last_seen")


def sensors_in_box(nwlng: float, nwlat: float, selng: float, selat: float, cache: Path) -> dict:
    """Every public outdoor sensor ever registered in the box (max_age=0), with
    position, model and lifetime. Cached: a second run reads the file."""
    if cache.exists():
        return json.loads(cache.read_text())
    params = {"fields": ",".join(SENSOR_LIST_FIELDS), "location_type": 0, "max_age": 0,
              "nwlng": nwlng, "nwlat": nwlat, "selng": selng, "selat": selat}
    payload = _retrying_get(f"{API}/sensors", params)
    payload["_fetched_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(payload))
    return payload


def rows_of(payload: dict) -> list[dict]:
    fields = payload["fields"]
    return [dict(zip(fields, row)) for row in payload["data"]]


# ── History ──────────────────────────────────────────────────────────────────
def history_cache_path(sensor_index: int, start: int, end: int, average: int, fields: Iterable[str]) -> Path:
    tag = hashlib.sha1(",".join(sorted(fields)).encode()).hexdigest()[:8]
    return C.RAW / "history" / str(int(sensor_index)) / f"{start}_{end}_a{average}_{tag}.json"


class Ledger:
    """Counts requests sent and points they were estimated to cost, across runs."""

    def __init__(self, path: Path):
        self.path = path
        self.d = json.loads(path.read_text()) if path.exists() else {"requests": 0, "rows": 0,
                                                                      "points_low": 0, "points_high": 0}

    def add(self, rows: int, fields: Iterable[str]):
        lo = HISTORY_BASE_POINTS + rows * sum(FIELD_POINTS[f][0] for f in fields)
        hi = HISTORY_BASE_POINTS + rows * sum(FIELD_POINTS[f][1] for f in fields)
        self.d["requests"] += 1
        self.d["rows"] += rows
        self.d["points_low"] += lo
        self.d["points_high"] += hi
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.d, indent=1))


_last_call = [0.0]


def history(sensor_index: int, start: int, end: int, average: int = C.HISTORY_AVERAGE_MIN,
            fields: Iterable[str] = C.HISTORY_FIELDS, ledger: Optional[Ledger] = None,
            use_cache: bool = True, retry_delays: Iterable[float] = RETRY_DELAYS,
            timeout: float = 60.0, retry_timeouts: bool = True) -> dict:
    """One Get Sensor History request for [start, end) (UNIX seconds, UTC).
    A cached response is returned without a request. Only a 200 is cached.
    retry_delays, timeout and retry_timeouts go to _retrying_get: the history
    download keeps the long defaults, the hourly job passes shorter ones and does
    not retry a request that timed out."""
    fields = tuple(fields)
    path = history_cache_path(sensor_index, start, end, average, fields)
    if use_cache and path.exists():
        return json.loads(path.read_text())
    wait = MIN_SECONDS_BETWEEN_HISTORY_CALLS - (time.monotonic() - _last_call[0])
    if wait > 0:
        time.sleep(wait)
    params = {"start_timestamp": int(start), "end_timestamp": int(end),
              "average": int(average), "fields": ",".join(fields)}
    try:
        payload = _retrying_get(f"{API}/sensors/{int(sensor_index)}/history", params,
                                delays=retry_delays, timeout=timeout, retry_timeouts=retry_timeouts)
    finally:
        _last_call[0] = time.monotonic()
    if ledger is not None:
        ledger.add(len(payload.get("data") or []), fields)
    if use_cache:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload))
    return payload


def windows(start: int, end: int, max_days: int = C.HISTORY_MAX_DAYS_PER_CALL) -> list[tuple[int, int]]:
    """Split [start, end) into requests of at most `max_days`."""
    step = max_days * 86400
    out, t = [], start
    while t < end:
        out.append((t, min(t + step, end)))
        t += step
    return out


def quote_points(rows: int, requests_: int, fields: Iterable[str] = C.HISTORY_FIELDS) -> dict:
    per_row_lo = sum(FIELD_POINTS[f][0] for f in fields)
    per_row_hi = sum(FIELD_POINTS[f][1] for f in fields)
    return {"low": HISTORY_BASE_POINTS * requests_ + rows * per_row_lo,
            "high": HISTORY_BASE_POINTS * requests_ + rows * per_row_hi,
            "points_per_row": [per_row_lo, per_row_hi],
            "points_per_request": HISTORY_BASE_POINTS}
