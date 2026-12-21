"""Build the sensor list (spec 1.1) and the quote for the history download (1.2).

    python -m alerts.sensors            # one Get Sensors Data call, then the quote

Steps: the eight training counties from Census TIGER (2020); one PurpleAir
sensor-list call over their bounding box (outdoor sensors, any age); each
sensor assigned to a county by point-in-polygon; then, per sensor, the hours
between max(2024-01-01, its creation) and min(2026-11-30, its last report),
split into requests of at most 180 days. Writes alerts/static/sensors.json
(committed) and alerts/eval/history_quote.json, and prints the quote.
No history is downloaded here.
"""
from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np

from . import config as C
from . import geo, purpleair as pa


def local_midnight_utc(day: str) -> int:
    d = datetime.fromisoformat(day).replace(tzinfo=ZoneInfo(C.LOCAL_TZ))
    return int(d.astimezone(timezone.utc).timestamp())


def two_channel(model) -> bool:
    """PA-II family sensors have channels A and B; PA-I sensors have one (no B,
    so every hour would fail the A/B rule). Unknown models are kept."""
    if not model:
        return True
    m = str(model).upper()
    return not (m.startswith("PA-I") and not m.startswith("PA-II"))


def build(refresh: bool = False) -> dict:
    cfc = geo.counties()
    polys = geo.shapes(cfc, "COUNTY")
    from shapely.ops import unary_union
    union = unary_union(list(polys.values()))
    xmin, ymin, xmax, ymax = union.bounds
    pad = 0.01
    raw_path = C.RAW / "sensors_training_box.json"
    if refresh and raw_path.exists():
        raw_path.rename(raw_path.with_suffix(f".{int(raw_path.stat().st_mtime)}.json"))
    payload = pa.sensors_in_box(xmin - pad, ymax + pad, xmax + pad, ymin - pad, raw_path)
    rows = pa.rows_of(payload)
    lat = [r["latitude"] for r in rows]
    lon = [r["longitude"] for r in rows]
    ok = [la is not None and lo is not None for la, lo in zip(lat, lon)]
    rows = [r for r, k in zip(rows, ok) if k]
    county = geo.assign([r["latitude"] for r in rows], [r["longitude"] for r in rows], polys)

    t0 = local_midnight_utc(C.HISTORY_START)
    t1 = local_midnight_utc((datetime.fromisoformat(C.HISTORY_END) + timedelta(days=1)).date().isoformat())
    sensors, plan = [], []
    for r, cf in zip(rows, county):
        # the request already asked for location_type 0; a sensor with no value
        # (one, silent since 2020) is kept as the server returned it
        if cf is None or int(r.get("location_type") or 0) != 0:
            continue
        s = {"sensor_index": int(r["sensor_index"]), "lat": round(float(r["latitude"]), 6),
             "lon": round(float(r["longitude"]), 6), "county_fips": cf,
             "county": C.TRAINING_COUNTIES[cf], "model": r.get("model"),
             "date_created": r.get("date_created"), "last_seen": r.get("last_seen"),
             "two_channel": two_channel(r.get("model"))}
        sensors.append(s)
        start = max(t0, int(s["date_created"] or t0))
        # last_seen is the last upload; the hour it falls in is the last one wanted
        end = min(t1, (int(s["last_seen"]) // 3600 + 1) * 3600 if s["last_seen"] else t1)
        start = (start // 3600) * 3600
        if not s["two_channel"] or end <= start:
            continue
        w = pa.windows(start, end)
        plan.append({"sensor_index": s["sensor_index"], "county_fips": cf, "start": start, "end": end,
                     "hours": (end - start) // 3600, "requests": len(w)})
    sensors.sort(key=lambda s: s["sensor_index"])
    plan.sort(key=lambda p: p["sensor_index"])

    in_dallas = [s for s in sensors if s["county_fips"] == C.OPERATING_COUNTY]
    plan_dallas = [p for p in plan if p["county_fips"] == C.OPERATING_COUNTY]
    hours = sum(p["hours"] for p in plan)
    reqs = sum(p["requests"] for p in plan)
    quote = {
        "written_by": "python -m alerts.sensors",
        "sensor_list_fetched_at_utc": payload.get("_fetched_at_utc"),
        "sensor_list_call": {"endpoint": "GET /v1/sensors", "fields": list(pa.SENSOR_LIST_FIELDS),
                             "location_type": 0, "max_age": 0,
                             "box": {"nwlng": xmin - pad, "nwlat": ymax + pad, "selng": xmax + pad, "selat": ymin - pad},
                             "sensors_returned": len(payload.get("data") or [])},
        "counties": {cf: C.TRAINING_COUNTIES[cf] for cf in sorted(C.TRAINING_COUNTIES)},
        "outdoor_sensors_in_training_counties": len(sensors),
        "outdoor_sensors_in_dallas_county": len(in_dallas),
        "by_county": dict(Counter(s["county"] for s in sensors)),
        "single_channel_skipped": sum(not s["two_channel"] for s in sensors),
        "models": dict(Counter(str(s["model"]) for s in sensors)),
        "history": {
            "endpoint": "GET /v1/sensors/:sensor_index/history",
            "average_minutes": C.HISTORY_AVERAGE_MIN,
            "fields": list(C.HISTORY_FIELDS),
            "date_range_local": [C.HISTORY_START, C.HISTORY_END],
            "range_utc": [datetime.fromtimestamp(t0, timezone.utc).isoformat(),
                          datetime.fromtimestamp(t1, timezone.utc).isoformat()],
            "max_days_per_request": C.HISTORY_MAX_DAYS_PER_CALL,
            "sensors_with_data_in_range": len(plan),
            "of_them_in_dallas_county": len(plan_dallas),
            "requests": reqs,
            "rows_upper_bound": hours,
            "points_upper_bound": pa.quote_points(hours, reqs),
            "minutes_at_one_request_per_second_at_least": math.ceil(reqs / 60),
            "dallas_county_only": {"requests": sum(p["requests"] for p in plan_dallas),
                                   "rows_upper_bound": sum(p["hours"] for p in plan_dallas),
                                   "points_upper_bound": pa.quote_points(sum(p["hours"] for p in plan_dallas),
                                                                         sum(p["requests"] for p in plan_dallas))},
            "rows_note": "upper bound: one row for every hour of each sensor's lifetime inside the range; "
                         "a sensor that was offline for part of it returns fewer rows and costs less",
        },
    }
    # options if the full download is too costly: shorter ranges
    opts = {}
    for label, start_day in (("from_2025-01-01", "2025-01-01"), ("from_2025-07-01", "2025-07-01")):
        ts = local_midnight_utc(start_day)
        h = r_ = n = 0
        for p in plan:
            s0 = max(p["start"], ts)
            if s0 >= p["end"]:
                continue
            n += 1
            h += (p["end"] - s0) // 3600
            r_ += len(pa.windows(s0, p["end"]))
        opts[label] = {"sensors": n, "requests": r_, "rows_upper_bound": h, "points_upper_bound": pa.quote_points(h, r_)}
    quote["history"]["shorter_options"] = opts

    C.STATIC.mkdir(parents=True, exist_ok=True)
    (C.STATIC / "sensors.json").write_text(json.dumps(
        {"written_by": "python -m alerts.sensors", "fetched_at_utc": payload.get("_fetched_at_utc"),
         "note": "outdoor PurpleAir sensors (location_type 0) in the eight training counties; "
                 "county by point-in-polygon against 2020 Census TIGER boundaries",
         "sensors": sensors}, indent=0))
    C.EVAL.mkdir(parents=True, exist_ok=True)
    (C.EVAL / "history_quote.json").write_text(json.dumps(quote, indent=1))
    (C.DATA / "history_plan.json").write_text(json.dumps(plan))
    return quote


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--refresh", action="store_true", help="fetch the sensor list again (keeps the old file)")
    a = ap.parse_args(argv)
    q = build(refresh=a.refresh)
    h = q["history"]
    print(f"Outdoor PurpleAir sensors in the 8 training counties: {q['outdoor_sensors_in_training_counties']:,} "
          f"(Dallas County: {q['outdoor_sensors_in_dallas_county']:,})")
    print("By county:", ", ".join(f"{k} {v}" for k, v in sorted(q["by_county"].items(), key=lambda kv: -kv[1])))
    print(f"History quote: {h['sensors_with_data_in_range']:,} sensors with data in "
          f"{h['date_range_local'][0]} to {h['date_range_local'][1]} (local), fields {', '.join(h['fields'])}, "
          f"average {h['average_minutes']} min")
    print(f"  requests: {h['requests']:,} (at most {h['max_days_per_request']} days each); "
          f"rows at most {h['rows_upper_bound']:,}")
    p = h["points_upper_bound"]
    print(f"  points at most: {p['low']:,} to {p['high']:,} "
          f"({p['points_per_request']} per request + {p['points_per_row'][0]} to {p['points_per_row'][1]} per row)")


if __name__ == "__main__":
    main()
