"""Hourly weather from Open-Meteo, one series per 0.1 degree grid cell.

Training uses the historical archive (archive-api.open-meteo.com, ERA5 and
ERA5-Land reanalysis): temperature_2m, relative_humidity_2m, wind_speed_10m,
wind_direction_10m, precipitation and boundary_layer_height. The hourly job uses
the forecast API (api.open-meteo.com) for the same variables at the current
hour. Each sensor is joined to the cell that contains it; the weather is read at
the cell's centre. Responses are cached in alerts/data/raw/weather/.

Units: temperature °C, relative humidity %, wind speed km/h (Open-Meteo's
default), wind direction degrees the wind comes FROM, precipitation mm,
boundary layer height m. Times are UTC hours.
"""
from __future__ import annotations

import json
import math
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from . import config as C

ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
FORECAST = "https://api.open-meteo.com/v1/forecast"
VARIABLES = ("temperature_2m", "relative_humidity_2m", "wind_speed_10m", "wind_direction_10m",
             "precipitation", "boundary_layer_height")
COLUMNS = {"temperature_2m": "w_temp", "relative_humidity_2m": "w_rh", "wind_speed_10m": "w_wind_speed",
           "wind_direction_10m": "w_wind_dir", "precipitation": "w_precip", "boundary_layer_height": "w_blh"}
USER_AGENT = "shared-skies-alerts/1.0"
CELL = 0.1


def cell_of(lat: float, lon: float) -> tuple[int, int]:
    """Integer index of the 0.1 degree cell that contains a point."""
    return int(math.floor(lat / CELL)), int(math.floor(lon / CELL))


def cell_centre(ix: tuple[int, int]) -> tuple[float, float]:
    return round((ix[0] + 0.5) * CELL, 4), round((ix[1] + 0.5) * CELL, 4)


def cell_key(ix: tuple[int, int]) -> str:
    return f"{ix[0]}_{ix[1]}"


def _get(url: str, params: dict, delays=(5, 15, 30, 60, 120), timeout: float = 120) -> dict:
    """GET with one try, then one more after each of `delays` seconds while the answer is a
    network error, 429 or 5xx. The archive download keeps the long defaults; the hourly job's
    current_for_cells passes shorter ones."""
    last = None
    for delay in (0, *delays):
        if delay:
            time.sleep(delay)
        try:
            r = requests.get(url, params=params, headers={"User-Agent": USER_AGENT}, timeout=timeout)
        except requests.RequestException as e:
            last = type(e).__name__
            continue
        if r.status_code == 200:
            return r.json()
        last = f"HTTP {r.status_code}: {r.text[:200]}"
        if r.status_code not in (429, 500, 502, 503, 504):
            break
    raise RuntimeError(f"Open-Meteo request failed ({last})")


def _frame(payload: dict) -> pd.DataFrame:
    h = payload["hourly"]
    df = pd.DataFrame({"time_utc": pd.to_datetime(h["time"], utc=True)})
    for v in VARIABLES:
        df[COLUMNS[v]] = pd.to_numeric(pd.Series(h.get(v, [None] * len(df))), errors="coerce")
    return df


def archive_cell(ix: tuple[int, int], start: str, end: str) -> pd.DataFrame:
    """Hourly archive weather for one cell, start..end (UTC dates, inclusive)."""
    path = C.RAW / "weather" / f"archive_{cell_key(ix)}_{start}_{end}.json"
    if path.exists():
        payload = json.loads(path.read_text())
    else:
        lat, lon = cell_centre(ix)
        payload = _get(ARCHIVE, {"latitude": lat, "longitude": lon, "start_date": start, "end_date": end,
                                 "hourly": ",".join(VARIABLES), "timezone": "GMT"})
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload))
    df = _frame(payload)
    df["cell"] = cell_key(ix)
    return df


def archive_for_cells(cells, start: str, end: str, pause_s: float = 1.0) -> pd.DataFrame:
    """Archive weather for every cell, one request per cell (cached)."""
    frames = []
    for i, ix in enumerate(sorted(set(cells))):
        cached = (C.RAW / "weather" / f"archive_{cell_key(ix)}_{start}_{end}.json").exists()
        frames.append(archive_cell(ix, start, end))
        if not cached:
            time.sleep(pause_s)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def current_for_cells(cells, past_hours: int = 13, delays=(5,), timeout: float = 30) -> pd.DataFrame:
    """Recent hourly weather for the hourly job: the past `past_hours` hours for
    every cell, in one multi-location forecast request. It is tried twice at most
    (30 s each, 5 s apart), so an Open-Meteo outage costs the job about a minute."""
    cells = sorted(set(cells))
    if not cells:
        return pd.DataFrame()
    lats = [cell_centre(ix)[0] for ix in cells]
    lons = [cell_centre(ix)[1] for ix in cells]
    payload = _get(FORECAST, {"latitude": ",".join(map(str, lats)), "longitude": ",".join(map(str, lons)),
                              "hourly": ",".join(VARIABLES), "past_hours": past_hours, "forecast_hours": 1,
                              "timezone": "GMT"}, delays=delays, timeout=timeout)
    items = payload if isinstance(payload, list) else [payload]
    frames = []
    for ix, p in zip(cells, items):
        df = _frame(p)
        df["cell"] = cell_key(ix)
        frames.append(df)
    return pd.concat(frames, ignore_index=True)


# ── CLI: the archive for every cell that holds a training sensor ─────────────
TRAINING_START_UTC = "2024-01-01"   # covers local 2024-01-01 00:00 (06:00 UTC)
TRAINING_END_UTC = "2026-12-01"     # covers local 2026-11-30 23:00 (05:00 UTC Dec 1)


def training_cells() -> list[tuple[int, int]]:
    sensors = {s["sensor_index"]: s for s in json.loads((C.STATIC / "sensors.json").read_text())["sensors"]}
    plan = json.loads((C.DATA / "history_plan.json").read_text())
    return sorted({cell_of(sensors[p["sensor_index"]]["lat"], sensors[p["sensor_index"]]["lon"]) for p in plan})


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Download the Open-Meteo archive for the training cells.")
    # A 35-month request weighs about 76 calls under Open-Meteo's free-tier
    # accounting (600 per minute, 5,000 per hour): one request every 10 s stays under both.
    ap.add_argument("--pause", type=float, default=10.0)
    a = ap.parse_args(argv)
    cells = training_cells()
    print(f"{len(cells)} cells, {TRAINING_START_UTC} to {TRAINING_END_UTC} UTC", flush=True)
    for i, ix in enumerate(cells, 1):
        cached = (C.RAW / "weather" / f"archive_{cell_key(ix)}_{TRAINING_START_UTC}_{TRAINING_END_UTC}.json").exists()
        df = archive_cell(ix, TRAINING_START_UTC, TRAINING_END_UTC)
        print(f"  {i}/{len(cells)} cell {cell_key(ix)}: {len(df)} hours"
              f"{' (cached)' if cached else ''}, blh present {int(df['w_blh'].notna().sum())}", flush=True)
        if not cached and i < len(cells):
            time.sleep(a.pause)


if __name__ == "__main__":
    main()
