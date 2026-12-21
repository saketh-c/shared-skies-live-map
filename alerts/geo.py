"""Geography: Census TIGER boundaries (counties, 2020 ZCTAs, 2020 tracts) and
distances. Boundaries come from the Census Bureau's TIGERweb map services as
GeoJSON and are cached in alerts/data/geo/ (gitignored), so a rerun never
downloads them twice. Offline use only (shapely, no geopandas)."""
from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import requests

from . import config as C

TIGERWEB = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb"
COUNTIES_LAYER = ("tigerWMS_Census2020", 82)            # 2020 Census counties
TRACTS_LAYER = ("tigerWMS_Census2020", 6)               # 2020 Census tracts
ZCTA_LAYER = ("PUMA_TAD_TAZ_UGA_ZCTA", 1)               # 2020 Census ZCTAs
USER_AGENT = "shared-skies-alerts/1.0"
EARTH_R_KM = 6371.0088


# ── Distances ────────────────────────────────────────────────────────────────
def haversine_km(lat1, lon1, lat2, lon2):
    """Great-circle distance in km (broadcasts)."""
    lat1, lon1, lat2, lon2 = (np.radians(np.asarray(v, dtype=float)) for v in (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_R_KM * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def bearing_deg(lat1, lon1, lat2, lon2):
    """Initial bearing from point 1 to point 2, degrees clockwise from north (0-360)."""
    p1, p2 = np.radians(np.asarray(lat1, dtype=float)), np.radians(np.asarray(lat2, dtype=float))
    dl = np.radians(np.asarray(lon2, dtype=float) - np.asarray(lon1, dtype=float))
    x = np.sin(dl) * np.cos(p2)
    y = np.cos(p1) * np.sin(p2) - np.sin(p1) * np.cos(p2) * np.cos(dl)
    return (np.degrees(np.arctan2(x, y)) + 360.0) % 360.0


def angle_diff_deg(a, b):
    """Smallest absolute difference between two compass directions."""
    d = np.abs((np.asarray(a, dtype=float) - np.asarray(b, dtype=float)) % 360.0)
    return np.minimum(d, 360.0 - d)


# ── TIGERweb ─────────────────────────────────────────────────────────────────
def _query(service: str, layer: int, params: dict, cache: Path) -> dict:
    """One TIGERweb query as GeoJSON, paged, cached in `cache`."""
    if cache.exists():
        return json.loads(cache.read_text())
    url = f"{TIGERWEB}/{service}/MapServer/{layer}/query"
    feats, offset = [], 0
    while True:
        q = {"f": "geojson", "outSR": 4326, "returnGeometry": "true",
             "resultOffset": offset, "resultRecordCount": 1000, **params}
        for attempt in range(5):
            try:
                r = requests.get(url, params=q, headers={"User-Agent": USER_AGENT}, timeout=120)
                if r.status_code == 200:
                    break
            except requests.RequestException:
                pass
            time.sleep(2 ** attempt)
        else:
            raise RuntimeError(f"TIGERweb query failed: {service}/{layer}")
        page = r.json()
        if "error" in page:
            raise RuntimeError(f"TIGERweb error: {page['error']}")
        got = page.get("features", [])
        feats += got
        if len(got) < 1000 and not page.get("exceededTransferLimit"):
            break
        offset += len(got)
    out = {"type": "FeatureCollection", "features": feats}
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out))
    return out


def counties() -> dict:
    """The eight training counties (2020 Census), GeoJSON."""
    codes = ",".join(f"'{c}'" for c in sorted(C.TRAINING_COUNTIES))
    return _query(*COUNTIES_LAYER, {"where": f"STATE='{C.STATE_FIPS}' AND COUNTY IN ({codes})",
                                    "outFields": "GEOID,STATE,COUNTY,NAME"},
                  C.GEO / "counties_2020.geojson")


def tracts() -> dict:
    """2020 Census tracts of the eight training counties, GeoJSON."""
    codes = ",".join(f"'{c}'" for c in sorted(C.TRAINING_COUNTIES))
    return _query(*TRACTS_LAYER, {"where": f"STATE='{C.STATE_FIPS}' AND COUNTY IN ({codes})",
                                  "outFields": "GEOID,STATE,COUNTY,TRACT"},
                  C.GEO / "tracts_2020.geojson")


def zctas_near(bbox) -> dict:
    """2020 ZCTAs that intersect a (min_lon, min_lat, max_lon, max_lat) box."""
    xmin, ymin, xmax, ymax = bbox
    return _query(*ZCTA_LAYER, {"where": "1=1", "geometry": f"{xmin},{ymin},{xmax},{ymax}",
                                "geometryType": "esriGeometryEnvelope", "inSR": 4326,
                                "spatialRel": "esriSpatialRelIntersects",
                                "outFields": "ZCTA5,GEOID,AREALAND,AREAWATER,INTPTLAT,INTPTLON,POP100"},
                  C.GEO / "zcta_2020_dallas_box.geojson")


def shapes(fc: dict, key: str):
    """{feature[key]: shapely geometry} for a GeoJSON FeatureCollection."""
    from shapely.geometry import shape
    return {f["properties"][key]: shape(f["geometry"]) for f in fc["features"]}


def assign(points_lat, points_lon, geoms: dict):
    """For each point, the key of the polygon that covers it (None if none).
    Boundaries count as inside (shapely `covers`)."""
    from shapely import points as make_points
    from shapely.prepared import prep
    prepared = [(k, prep(g)) for k, g in geoms.items()]
    pts = make_points(np.asarray(points_lon, dtype=float), np.asarray(points_lat, dtype=float))
    out = []
    for p in pts:
        hit = None
        for k, g in prepared:
            if g.covers(p):
                hit = k
                break
        out.append(hit)
    return out
