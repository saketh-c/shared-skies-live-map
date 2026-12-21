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
  nearby could serve them. This needs alerts/data/panel.npz, so run
  `python -m alerts.dataset` first. A sensor with no rows in those 30 days
  (offline, or newer than the history) is kept.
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
from . import geo

ACTIVE_DAYS = 30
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


def labels(zcta: str) -> tuple[str, str, bool]:
    if zcta in NAMED:
        en, es = NAMED[zcta]
        return en, es, True
    return f"ZIP {zcta}", f"el código postal {zcta}", False


def build(P: dict | None = None) -> dict:
    """P: the history panel (default: alerts/data/panel.npz)."""
    from shapely.geometry import Point
    sens_doc = json.loads((C.STATIC / "sensors.json").read_text())
    fetched = int(datetime.fromisoformat(sens_doc["fetched_at_utc"]).timestamp())
    if P is None:
        from .dataset import PANEL, load_panel
        if not PANEL.exists():
            raise SystemExit(f"{PANEL} is missing: run python -m alerts.dataset first")
        P = load_panel()
    window = P["times"][-ACTIVE_DAYS * 24:].tz_convert(C.LOCAL_TZ)
    window_local = f"{window[0].date().isoformat()} to {window[-1].date().isoformat()}"
    broken = failed_cleaning(P)
    active = active_sensors(sens_doc["sensors"], fetched)
    excluded = {s["sensor_index"]: broken[s["sensor_index"]] for s in active if s["sensor_index"] in broken}
    sensors = [s for s in active if s["sensor_index"] not in excluded]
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
                                                      f"(local {window_local})",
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
        },
        "sensors": {str(i): {"lat": round(by_id[i]["lat"], 5), "lon": round(by_id[i]["lon"], 5),
                             "county": by_id[i]["county"]} for i in used},
        "zips": dict(sorted(zips.items())),
    }


FRONTEND_COPY = C.REPO / "frontend" / "src" / "data" / "alerts_zip_index.json"


def main():
    doc = build()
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
