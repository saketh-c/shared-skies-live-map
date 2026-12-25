"""Precompute alerts/static/zip_index.json (spec Phase 2).

    python -m alerts.zips

For every Dallas County ZIP code (a 2020 Census ZCTA that overlaps Dallas
County), the sensors inside it or within 1.5 km of it, and the nearest sensor
and its distance. The hourly job and the Alerts tab both read this file.

* Sensors: the outdoor, two-channel PurpleAir sensors of the eight training
  counties (alerts/static/sensors.json) that reported in the 30 days before the
  sensor list was fetched. A sensor silent for longer is treated as gone; short
  outages are handled at run time by the 2-hour stale rule.
* A sensor is also treated as gone if it reported in the last 30 days of the
  history download but every hour it reported then failed the cleaning rules
  (for example a sensor stuck above the range rule's 1,000 µg/m³). Such a sensor
  would leave its ZIPs at "No current data" for good, while a working sensor
  nearby could serve them.
* So is a sensor whose hours mostly failed those rules when the air was not
  clean: in the last 14 days of the history, fewer than half of at least 24
  hours in which either channel read 10 µg/m³ or more passed. One of its
  channels is usually dead or drifting. It looks fine in clean air, so its ZIPs
  would lose their reading just when the air gets worse. rule_check tries this
  rule on the history (alerts/eval/sensor_rule_check.json).
* Both rules need alerts/data/panel.npz, so run `python -m alerts.dataset`
  first. A sensor with no rows in those days (offline, or newer than the
  history) is kept.
* "Within 1.5 km of the ZIP" is the distance from the sensor to the ZCTA
  polygon (0 inside it).
* The nearest-sensor distance is measured from the ZCTA's Census internal point,
  which stands for a typical spot in the ZIP. It is used only when no sensor is
  inside the ZIP or within 1.5 km, and the distance note is added when it is
  more than 2 km.
* Distances use a local flat projection centred on Dallas County (error well
  under 1% at these distances).
* Labels: "West Dallas" for 75212 (the spec's example); every other ZIP is
  "ZIP 75xxx" (Spanish "el código postal 75xxx"), because we add a
  neighborhood name only where we are sure of it.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone

import numpy as np

from . import config as C
from . import features as F
from . import geo

ACTIVE_DAYS = 30
CHECK_DAYS = 30                 # rule_check looks this far ahead, from every 30th day of the history
MIN_OVERLAP_KM2 = 0.005         # about one city block. ZCTAs and counties are both built
                                # from census blocks, so a real overlap is at least a block;
                                # anything smaller is edge noise
LAT0 = 32.8                     # centre of the local projection
KM_PER_DEG_LAT = math.pi * geo.EARTH_R_KM / 180.0
NAMED = {"75212": ("West Dallas", "West Dallas")}


def project(lon, lat):
    """lon/lat degrees -> local x/y km (equirectangular about LAT0)."""
    lon, lat = np.asarray(lon, dtype=float), np.asarray(lat, dtype=float)
    return lon * KM_PER_DEG_LAT * math.cos(math.radians(LAT0)), lat * KM_PER_DEG_LAT


def projected(geom):
    from shapely.ops import transform
    return transform(lambda x, y, z=None: project(x, y), geom)


def active_sensors(sensors: list[dict], fetched_at: int) -> list[dict]:
    cut = fetched_at - ACTIVE_DAYS * 86400
    return [s for s in sensors if s.get("two_channel", True) and (s.get("last_seen") or 0) >= cut]


def failed_cleaning(P: dict, days: int = ACTIVE_DAYS) -> dict[int, int]:
    """Sensors that reported in the last `days` days of the history panel (alerts.dataset) but
    whose every reported hour there failed the cleaning rules: {sensor_index: hours reported}."""
    n = days * 24
    reported = (np.isfinite(P["a"][-n:]) | np.isfinite(P["b"][-n:])).sum(axis=0)
    valid = np.isfinite(P["pm"][-n:]).sum(axis=0)
    return {int(P["ids"][j]): int(reported[j]) for j in np.flatnonzero((reported > 0) & (valid == 0))}


def failed_when_not_clean(P: dict, days: int = C.NOT_CLEAN_DAYS) -> dict[int, tuple[int, int]]:
    """Sensors whose hours in the last `days` days of the history panel mostly failed the cleaning rules
    when the air was not clean: {sensor_index: (those hours, how many of them passed)}."""
    n = days * 24
    hours, passed = F.not_clean_hours(P["a"][-n:], P["b"][-n:], P["pm"][-n:])
    return {int(P["ids"][j]): (int(hours[j]), int(passed[j])) for j in np.flatnonzero(F.mostly_fails(hours, passed))}


def rule_check(P: dict) -> dict:
    """Do the sensors these rules leave out go on failing? At every 30th day of the history, both rules
    judge each sensor that reported in the 30 days before, from the days before only; then the next 30
    days show how many of its not-clean hours passed the cleaning rules. A sensor with fewer than
    C.NOT_CLEAN_MIN_HOURS such hours in those next 30 days is not counted, for it shows too little."""
    T, ahead = P["pm"].shape[0], CHECK_DAYS * 24
    dates = list(range(T - ahead, ACTIVE_DAYS * 24 - 1, -ahead))
    keys = ("left_out", "left_out_hours", "left_out_passed", "left_out_but_80_percent_passed",
            "kept", "kept_hours", "kept_passed", "kept_but_mostly_failed")
    res = {"every_hour_failed": dict.fromkeys(keys, 0), "both_rules": dict.fromkeys(keys, 0)}
    for t in dates:
        past = {k: P[k][:t] for k in ("a", "b", "pm")} | {"ids": P["ids"]}
        n = ACTIVE_DAYS * 24
        reported = (np.isfinite(past["a"][-n:]) | np.isfinite(past["b"][-n:])).any(axis=0)
        hours, passed = F.not_clean_hours(P["a"][t:t + ahead], P["b"][t:t + ahead], P["pm"][t:t + ahead])
        seen = reported & (hours >= C.NOT_CLEAN_MIN_HOURS)
        old = np.isin(P["ids"], list(failed_cleaning(past)))
        for rule, out in (("every_hour_failed", old),
                          ("both_rules", old | np.isin(P["ids"], list(failed_when_not_clean(past))))):
            r = res[rule]
            for name, group in (("left_out", seen & out), ("kept", seen & ~out)):
                r[name] += int(group.sum())
                r[f"{name}_hours"] += int(hours[group].sum())
                r[f"{name}_passed"] += int(passed[group].sum())
            r["left_out_but_80_percent_passed"] += int((seen & out & (passed >= 0.8 * hours)).sum())
            r["kept_but_mostly_failed"] += int((seen & ~out & (2 * passed < hours)).sum())
    for r in res.values():
        for name in ("left_out", "kept"):
            n = r[f"{name}_hours"]
            r[f"{name}_share_passed"] = round(r[f"{name}_passed"] / n, 4) if n else None
    local = P["times"].tz_convert(C.LOCAL_TZ)
    return {
        "written_by": "python -m alerts.zips",
        "what": "Each count is one sensor at one date. Hours: its not-clean hours in the 30 days after the date.",
        "dates": len(dates), "first_date_local": local[dates[-1]].date().isoformat(),
        "last_date_local": local[dates[0]].date().isoformat(), "days_ahead": CHECK_DAYS,
        "not_clean_cf1_ug_m3": C.NOT_CLEAN_CF1, "min_hours": C.NOT_CLEAN_MIN_HOURS, "days_judged": C.NOT_CLEAN_DAYS,
        "rules": res,
    }


def labels(zcta: str) -> tuple[str, str, bool]:
    if zcta in NAMED:
        en, es = NAMED[zcta]
        return en, es, True
    return f"ZIP {zcta}", f"el código postal {zcta}", False


def panel() -> dict:
    """The history panel, alerts/data/panel.npz."""
    from .dataset import PANEL, load_panel
    if not PANEL.exists():
        raise SystemExit(f"{PANEL} is missing: run python -m alerts.dataset first")
    return load_panel()


def build(P: dict | None = None) -> dict:
    """P: the history panel (default: alerts/data/panel.npz)."""
    from shapely.geometry import Point
    sens_doc = json.loads((C.STATIC / "sensors.json").read_text())
    fetched = int(datetime.fromisoformat(sens_doc["fetched_at_utc"]).timestamp())
    if P is None:
        P = panel()

    def window_local(days: int) -> str:
        window = P["times"][-days * 24:].tz_convert(C.LOCAL_TZ)
        return f"{window[0].date().isoformat()} to {window[-1].date().isoformat()}"

    broken, weak = failed_cleaning(P), failed_when_not_clean(P)
    active = active_sensors(sens_doc["sensors"], fetched)
    ids = [s["sensor_index"] for s in active]
    excluded = {s: broken[s] for s in ids if s in broken}
    excluded_weak = {s: weak[s] for s in ids if s in weak and s not in broken}
    sensors = [s for s in active if s["sensor_index"] not in excluded and s["sensor_index"] not in excluded_weak]
    sx, sy = project([s["lon"] for s in sensors], [s["lat"] for s in sensors])
    spts = [Point(x, y) for x, y in zip(sx, sy)]

    county = geo.shapes(geo.counties(), "COUNTY")[C.OPERATING_COUNTY]
    county_km = projected(county)
    fc = geo.zctas_near(county.bounds)

    zips, dropped = {}, []
    for f in fc["features"]:
        p = f["properties"]
        zcta = p["ZCTA5"]
        from shapely.geometry import shape
        g = shape(f["geometry"])
        gk = projected(g)
        overlap = gk.intersection(county_km).area
        if overlap < MIN_OVERLAP_KM2:
            if overlap > 0:
                dropped.append({"zip": zcta, "overlap_km2": round(overlap, 4)})
            continue
        ipx, ipy = project(float(p["INTPTLON"]), float(p["INTPTLAT"]))
        d_poly = np.array([gk.distance(pt) for pt in spts])
        d_ip = np.hypot(sx - ipx, sy - ipy)
        inside = [sensors[i]["sensor_index"] for i in np.flatnonzero(d_poly == 0)]
        near = [sensors[i]["sensor_index"] for i in np.flatnonzero((d_poly > 0) & (d_poly <= C.ZIP_BUFFER_KM))]
        j = int(np.argmin(d_ip))
        nearest_km = float(d_ip[j])
        use_nearest = not inside and not near
        en, es, named = labels(zcta)
        xmin, ymin, xmax, ymax = g.bounds
        zips[zcta] = {
            "label": en, "label_es": es, "named": named,
            "sensors": inside + near,
            "sensors_inside": inside,
            "nearest": {"sensor_index": sensors[j]["sensor_index"], "km": round(nearest_km, 2)},
            "uses_nearest": use_nearest,
            "distance_note": bool(use_nearest and nearest_km > C.DISTANCE_NOTE_KM),
            "share_in_dallas_county": round(overlap / gk.area, 3),
            "population_2020": int(p.get("POP100") or 0),
            "bbox": [round(ymin, 4), round(xmin, 4), round(ymax, 4), round(xmax, 4)],
            "center": [round(float(p["INTPTLAT"]), 4), round(float(p["INTPTLON"]), 4)],
        }
    used = sorted({s for z in zips.values() for s in z["sensors"] + [z["nearest"]["sensor_index"]]})
    by_id = {s["sensor_index"]: s for s in sensors}
    return {
        "written_by": "python -m alerts.zips",
        "built_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sources": {
            "zcta": "Census TIGERweb, 2020 Census ZIP Code Tabulation Areas",
            "county": "Census TIGERweb, 2020 Census counties (Dallas County, 48113)",
            "sensors": f"alerts/static/sensors.json (sensor list fetched {sens_doc['fetched_at_utc']})",
        },
        "rules": {
            "zip_buffer_km": C.ZIP_BUFFER_KM, "distance_note_km": C.DISTANCE_NOTE_KM,
            "active_days": ACTIVE_DAYS, "min_overlap_km2": MIN_OVERLAP_KM2,
            "nearest_measured_from": "the ZCTA's Census internal point",
            "excluded_if_every_hour_failed_cleaning": f"in the last {ACTIVE_DAYS} days of the history "
                                                      f"(local {window_local(ACTIVE_DAYS)})",
            "excluded_if_mostly_failed_when_not_clean": f"in the last {C.NOT_CLEAN_DAYS} days of the history (local "
                                                        f"{window_local(C.NOT_CLEAN_DAYS)}), fewer than half of at "
                                                        f"least {C.NOT_CLEAN_MIN_HOURS} hours with a channel at "
                                                        f"{C.NOT_CLEAN_CF1:g} µg/m³ or more passed cleaning",
        },
        "counts": {
            "zips": len(zips),
            "zips_with_sensor_inside_or_within_buffer": sum(1 for z in zips.values() if z["sensors"]),
            "zips_using_nearest": sum(1 for z in zips.values() if z["uses_nearest"]),
            "zips_with_distance_note": sum(1 for z in zips.values() if z["distance_note"]),
            "active_sensors_considered": len(sensors),
            "sensors_used": len(used),
            "slivers_dropped": dropped,
            "excluded_failed_cleaning": {str(k): {"hours_reported": v} for k, v in sorted(excluded.items())},
            "excluded_failed_when_not_clean": {str(k): {"hours_not_clean": h, "hours_passed": p}
                                               for k, (h, p) in sorted(excluded_weak.items())},
        },
        "sensors": {str(i): {"lat": round(by_id[i]["lat"], 5), "lon": round(by_id[i]["lon"], 5),
                             "county": by_id[i]["county"]} for i in used},
        "zips": dict(sorted(zips.items())),
    }


FRONTEND_COPY = C.REPO / "frontend" / "src" / "data" / "alerts_zip_index.json"


def main():
    P = panel()
    check = C.EVAL / "sensor_rule_check.json"
    check.write_text(json.dumps(rule_check(P), indent=1) + "\n")
    print(f"wrote {check.relative_to(C.REPO)}")
    doc = build(P)
    text = json.dumps(doc, indent=1, ensure_ascii=False) + "\n"
    out = C.STATIC / "zip_index.json"
    out.write_text(text)
    print(json.dumps(doc["counts"], indent=1))
    print(f"wrote {out.relative_to(C.REPO)}")
    if FRONTEND_COPY.parent.exists():          # the Alerts tab reads its own copy (kept identical)
        FRONTEND_COPY.write_text(text)
        print(f"wrote {FRONTEND_COPY.relative_to(C.REPO)}")


if __name__ == "__main__":
    main()
