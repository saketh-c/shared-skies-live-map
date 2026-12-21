"""Download the PurpleAir hourly history for the training sensors (spec 1.2).

Approval gate 1: this spends PurpleAir points, so it refuses to download
without --approved. Without the flag it prints the quote (sensor count, date
range, fields, number of API calls and estimated points) and exits.

    python -m alerts.download                          # the quote only
    python -m alerts.download --approved               # the approved download
    python -m alerts.download --from 2025-01-01        # quote for a cheaper option
    python -m alerts.download --dallas-only            # quote for Dallas County only

The plan comes from alerts/data/history_plan.json (written by alerts.sensors).
Every response is cached under alerts/data/raw/history/, so a rerun resumes
where it stopped and nothing is downloaded twice. The estimated points of every
request sent are added to alerts/data/history_ledger.json. A 402 (out of
points) stops the run at once; any other failed window is listed in
alerts/data/history_failures.json and the run goes on.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from datetime import datetime, timezone

from . import config as C
from . import purpleair as pa
from .sensors import local_midnight_utc


def load_plan(start_day: str | None = None, dallas_only: bool = False) -> list[dict]:
    plan = json.loads((C.DATA / "history_plan.json").read_text())
    t_from = local_midnight_utc(start_day) if start_day else None
    out = []
    for p in plan:
        if dallas_only and p["county_fips"] != C.OPERATING_COUNTY:
            continue
        start, end = int(p["start"]), int(p["end"])
        if t_from is not None:
            start = max(start, t_from)
        if start >= end:
            continue
        out.append({**p, "start": start, "end": end})
    return out


def requests_of(plan: list[dict]) -> list[tuple[int, int, int]]:
    """(sensor_index, start, end) for every request of at most 180 days."""
    return [(p["sensor_index"], a, b) for p in plan for a, b in pa.windows(p["start"], p["end"])]


def is_cached(sensor_index: int, start: int, end: int) -> bool:
    return pa.history_cache_path(sensor_index, start, end, C.HISTORY_AVERAGE_MIN, C.HISTORY_FIELDS).exists()


def quote(plan: list[dict]) -> dict:
    reqs = requests_of(plan)
    todo = [r for r in reqs if not is_cached(*r)]
    rows_max = sum((b - a) // 3600 for _, a, b in todo)
    pts = pa.quote_points(rows_max, len(todo))
    first = min((p["start"] for p in plan), default=None)
    last = max((p["end"] for p in plan), default=None)
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="minutes") if t else None
    return {
        "sensors": len(plan),
        "sensors_by_county": dict(sorted(Counter(C.TRAINING_COUNTIES[p["county_fips"]] for p in plan).items())),
        "date_range_utc": [iso(first), iso(last)],
        "average_minutes": C.HISTORY_AVERAGE_MIN,
        "fields": list(C.HISTORY_FIELDS),
        "api_calls_total": len(reqs),
        "api_calls_already_cached": len(reqs) - len(todo),
        "api_calls_to_send": len(todo),
        "rows_at_most": rows_max,
        "points_estimate": [pts["low"], pts["high"]],
        "points_per_row": pts["points_per_row"],
        "points_per_request": pts["points_per_request"],
    }


def print_quote(q: dict) -> None:
    print("PurpleAir history download, quote")
    print(f"  sensors:      {q['sensors']}  {q['sensors_by_county']}")
    print(f"  date range:   {q['date_range_utc'][0]} to {q['date_range_utc'][1]} (UTC)")
    print(f"  fields:       {', '.join(q['fields'])}, average={q['average_minutes']} min")
    print(f"  API calls:    {q['api_calls_to_send']} to send "
          f"({q['api_calls_total']} in all, {q['api_calls_already_cached']} already cached)")
    print(f"  rows:         at most {q['rows_at_most']:,}")
    print(f"  points:       at most {q['points_estimate'][0]:,} to {q['points_estimate'][1]:,} "
          f"({q['points_per_request']} per call plus {q['points_per_row'][0]} to {q['points_per_row'][1]} per row)")


def download(plan: list[dict], max_calls: int) -> int:
    ledger = pa.Ledger(C.DATA / "history_ledger.json")
    failures_path = C.DATA / "history_failures.json"
    failures = json.loads(failures_path.read_text()) if failures_path.exists() else []
    todo = [r for r in requests_of(plan) if not is_cached(*r)]
    if len(todo) > max_calls:
        print(f"refusing: {len(todo)} calls to send is more than the approved {max_calls}")
        return 3
    t0 = time.monotonic()
    for i, (sid, a, b) in enumerate(todo, 1):
        try:
            payload = pa.history(sid, a, b, ledger=ledger)
            n = len(payload.get("data") or [])
            status = f"{n} rows"
        except pa.OutOfPoints as e:
            print(f"STOP: {e}")
            return 2
        except pa.PurpleAirError as e:
            failures.append({"sensor_index": sid, "start": a, "end": b, "error": str(e),
                             "at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")})
            failures_path.write_text(json.dumps(failures, indent=1))
            status = f"FAILED ({e})"
        if i % 10 == 0 or i == len(todo) or status.startswith("FAILED"):
            d = ledger.d
            print(f"  {i}/{len(todo)} sensor {sid}: {status}; so far {d['requests']} calls, "
                  f"{d['rows']:,} rows, about {d['points_low']:,} to {d['points_high']:,} points, "
                  f"{time.monotonic() - t0:.0f} s", flush=True)
    print(f"done: {len(failures)} failed windows listed in {failures_path.name}" if failures else "done")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--approved", action="store_true",
                    help="download (approval gate 1); without it only the quote is printed")
    ap.add_argument("--from", dest="start_day", help="start at this local date instead of 2024-01-01")
    ap.add_argument("--dallas-only", action="store_true", help="only Dallas County sensors")
    ap.add_argument("--max-calls", type=int, default=None,
                    help="refuse if more calls than this would be sent (default: the quoted count)")
    a = ap.parse_args(argv)
    plan = load_plan(a.start_day, a.dallas_only)
    q = quote(plan)
    print_quote(q)
    if not a.approved:
        print("\nNot downloading: rerun with --approved once the quote is approved.")
        return 1
    return download(plan, a.max_calls if a.max_calls is not None else q["api_calls_to_send"])


if __name__ == "__main__":
    sys.exit(main())
