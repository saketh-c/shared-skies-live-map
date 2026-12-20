"""Per-sensor daily weather from the Open-Meteo Historical Archive, for the
repaired training table (pipeline/build_training_table.py).

Why: in the August table every sensor carries exactly one weather source for
most of its history, Open-Meteo or NASA POWER, so the weather columns double as
a sensor fingerprint (defect D4), and live serving uses Open-Meteo only. This
pulls the Open-Meteo archive for every sensor that has any row from another
source, so the rebuilt table has one weather source.

The request is the one "8-8-26 huge retrain/scripts/pull_weather.py" made on
PACE (same endpoint, same six daily variables, wind in m/s, UTC days). That
script could not be imported here: it creates ~/scratch directories at import
and reads a PACE-only sensor selection file, so fetch_om() below is copied from
it and paced for the free tier instead of sleeping on HTTP 429.

Free-tier cost, measured 2026-12-19 from the X-RateLimit-Cost header: one call
costs (days / 14) x (variables / 10), e.g. 87.6 for 2021-01-01..2026-08-07.
Limits are 600 a minute, 5,000 an hour and 10,000 a day. This script spends at
most HOURLY_BUDGET an hour and stops cleanly when the daily limit is reached;
rerun it the next UTC day and it resumes (finished sensors are skipped).

No PurpleAir points are spent. Needs no API key.

Usage (from the repo root):
    python pipeline/pull_weather_openmeteo.py                # sensors that need it
    python pipeline/pull_weather_openmeteo.py --drift-sample 12
    python pipeline/pull_weather_openmeteo.py --all          # every sensor (about 21,000 weights)

Cache: pipeline/data_pull_cache/openmeteo_archive/om_<sensor_id>.json (not
committed). --drift-sample writes drift_<sensor_id>.json next to them: repulls
of sensors that already have Open-Meteo weather, used only to measure how far
the archive has moved since the earlier pulls.
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import pandas as pd

try:  # python.org macOS builds ship without a CA bundle; certifi supplies one
    import certifi
    SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    SSL_CONTEXT = ssl.create_default_context()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_TABLE = os.path.join(ROOT, "8-8-26 huge retrain", "dataset", "p2_processed_v3.parquet")
OUT = os.path.join(ROOT, "pipeline", "data_pull_cache", "openmeteo_archive")

OM_URL = "https://archive-api.open-meteo.com/v1/archive"
OM_DAILY = ("temperature_2m_mean,relative_humidity_2m_mean,"
            "surface_pressure_mean,wind_speed_10m_max,wind_gusts_10m_max,"
            "precipitation_sum")
N_VARS = len(OM_DAILY.split(","))
HOURLY_BUDGET = 4500.0      # of 5,000
MINUTE_BUDGET = 450.0       # of 600


class DailyLimit(Exception):
    pass


def call_cost(d0: str, d1: str) -> float:
    days = (pd.Timestamp(d1) - pd.Timestamp(d0)).days + 1
    return max(days / 14.0, 1.0) * (N_VARS / 10.0)


class Pacer:
    """Keeps spending under the per-minute and per-hour budgets."""

    def __init__(self):
        self.spent = []   # (time, cost)

    def wait_for(self, cost: float) -> None:
        while True:
            now = time.time()
            self.spent = [(t, c) for t, c in self.spent if now - t < 3600]
            hour = sum(c for _, c in self.spent)
            minute = sum(c for t, c in self.spent if now - t < 60)
            if hour + cost <= HOURLY_BUDGET and minute + cost <= MINUTE_BUDGET:
                return
            time.sleep(5)

    def record(self, cost: float) -> None:
        self.spent.append((time.time(), cost))


def fetch_om(lat: float, lon: float, d0: str, d1: str, pacer: Pacer):
    """One archive call. Returns the parsed JSON, or None after repeated
    failures. Raises DailyLimit when the free daily quota is used up."""
    params = urllib.parse.urlencode({
        "latitude": "%.5f" % lat, "longitude": "%.5f" % lon,
        "start_date": d0, "end_date": d1,
        "daily": OM_DAILY, "wind_speed_unit": "ms",
        "timezone": "UTC",
    })
    for attempt in range(6):
        pacer.wait_for(call_cost(d0, d1))
        req = urllib.request.Request(OM_URL + "?" + params,
                                     headers={"User-Agent": "shared-skies-training-table"})
        try:
            with urllib.request.urlopen(req, timeout=180, context=SSL_CONTEXT) as r:
                cost = float(r.headers.get("X-RateLimit-Cost") or call_cost(d0, d1))
                pacer.record(cost)
                j = json.loads(r.read())
            if "daily" in j:
                j["_cost"] = cost
                return j
            reason = str(j.get("reason", ""))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            reason = "HTTP %d %s" % (e.code, body)
            pacer.record(call_cost(d0, d1))
        except Exception as e:  # network error or timeout
            reason = "%s: %s" % (type(e).__name__, e)
            if "CERTIFICATE_VERIFY_FAILED" in reason:
                raise SystemExit("TLS certificate check failed: %s" % reason)
        if "daily" in reason.lower() and "limit" in reason.lower():
            raise DailyLimit(reason)
        print("  attempt %d failed: %s" % (attempt + 1, reason[:200]), flush=True)
        time.sleep(65 if "limit" in reason.lower() else 15)
    return None


def sensor_windows(table: pd.DataFrame) -> pd.DataFrame:
    """One row per sensor: coordinates, first and last day in the table, and
    whether every row already has Open-Meteo weather."""
    g = table.groupby("sensor_id").agg(
        latitude=("latitude", "first"), longitude=("longitude", "first"),
        d0=("date", "min"), d1=("date", "max"),
        n=("date", "size"),
        n_om=("weather_source", lambda s: int((s == "open_meteo").sum())),
    ).reset_index()
    g["all_open_meteo"] = g["n_om"] == g["n"]
    return g


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--all", action="store_true", help="pull every sensor, not only those that need it")
    ap.add_argument("--drift-sample", type=int, default=0,
                    help="repull this many sensors that already have Open-Meteo weather (drift check only)")
    ap.add_argument("--limit", type=int, default=0, help="stop after this many calls (testing)")
    args = ap.parse_args()

    os.makedirs(OUT, exist_ok=True)
    table = pd.read_parquet(SOURCE_TABLE, columns=["sensor_id", "date", "latitude", "longitude",
                                                   "weather_source"])
    table["date"] = pd.to_datetime(table["date"]).dt.normalize()
    win = sensor_windows(table)

    if args.drift_sample:
        todo = (win[win["all_open_meteo"]].sort_values("sensor_id")
                .sample(n=args.drift_sample, random_state=0))
        prefix = "drift"
    else:
        todo = win if args.all else win[~win["all_open_meteo"]]
        prefix = "om"
    todo = todo.sort_values("sensor_id")
    total_cost = sum(call_cost(str(r.d0.date()), str(r.d1.date())) for r in todo.itertuples())
    print("[weather] %d sensors to cover, about %.0f call-weights in all" % (len(todo), total_cost),
          flush=True)

    pacer = Pacer()
    done = failed = calls = 0
    spent = 0.0
    for r in todo.itertuples():
        path = os.path.join(OUT, "%s_%d.json" % (prefix, int(r.sensor_id)))
        if os.path.exists(path):
            done += 1
            continue
        d0, d1 = str(r.d0.date()), str(r.d1.date())
        try:
            j = fetch_om(float(r.latitude), float(r.longitude), d0, d1, pacer)
        except DailyLimit as e:
            print("[weather] daily limit reached after %d sensors (%s). Rerun after 00:00 UTC."
                  % (done, str(e)[:120]), flush=True)
            return 2
        calls += 1
        if j is None:
            failed += 1
            print("[weather] sensor %d failed; will be retried on the next run" % r.sensor_id, flush=True)
            if args.limit and calls >= args.limit:
                break
            continue
        spent += j.get("_cost", 0.0)
        j["_request"] = {"sensor_id": int(r.sensor_id), "latitude": float(r.latitude),
                         "longitude": float(r.longitude), "start_date": d0, "end_date": d1,
                         "pulled_at_utc": pd.Timestamp.now(tz="UTC").isoformat()}
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(j, f)
        os.replace(tmp, path)
        done += 1
        if done % 10 == 0:
            print("[weather] %d/%d done, %d failed, %.0f weights spent this run"
                  % (done, len(todo), failed, spent), flush=True)
        if args.limit and calls >= args.limit:
            break
    print("[weather] finished: %d/%d cached, %d failed, %.0f weights spent this run"
          % (done, len(todo), failed, spent), flush=True)
    return 0 if failed == 0 and done == len(todo) else 1


if __name__ == "__main__":
    sys.exit(main())
