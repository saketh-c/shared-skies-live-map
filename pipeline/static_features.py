"""Static physical layers at points: elevation, road density, industrial point
emissions, population density and impervious surface.

    python pipeline/static_features.py            # sensors, EPA monitor sites and tracts

Where this came from
    Ported from the retired research repo, shared-skies-aqnet,
    research/aqnet2/fetchers2.py at commit d7fd9ae (functions _static_dem,
    _static_roads, _nei_columns, _nei_facilities, _static_nei, _static_pop,
    _static_imperv, _probe_download, _bilinear). That repo is retired; this is
    a copy, not a dependency. What changed in the port:
      * values are computed AT POINTS (sensors, monitors, tract internal
        points), not on a 0.01-degree lattice that is then joined;
      * road length and facility emissions are summed inside true circles
        around each point (the original used square windows on the lattice);
      * elevation comes from the public Terrain Tiles on AWS (zoom 9, about
        265 m), because the NOAA server that holds ETOPO 2022 did not answer
        from this machine on 2026-12-19; the ETOPO reader is kept as the
        fallback;
      * impervious surface is read from the MRLC web coverage service
        (NLCD 2021), because the direct file addresses the original used
        answer 403/404;
      * population density uses each tract's real area from the tract
        polygons in this repo (the original guessed area from centroid
        spacing because it had no polygons);
      * one NEI year (2020) is used as a fixed layer. It describes emissions
        before the first day of the training table, so it cannot carry
        information from the days being predicted.

Columns (a source that cannot be fetched leaves its columns out; nothing is
ever filled in):
    st_elev            surface elevation, m (Terrain Tiles; ETOPO 2022 as fallback)
    st_road_km_1km     km of primary and secondary road within 1 km (TIGER 2023)
    st_road_km_5km     the same within 5 km
    st_nei_pm25_5km    primary PM2.5 from NEI 2020 facilities within 5 km, short tons a year
    st_nei_pm25_20km   the same within 20 km
    st_pop_density     people per km2 of the census tract the point is in
    st_imperv_1km      NLCD 2021 impervious surface, percent, mean over about 1 km

All of these are fixed layers: the live server could ship them as one small
table of 6,896 tract values, with no new live data source.

Writes pipeline/static_covariates_{sensors,monitors,tracts}.parquet and
pipeline/static_covariates.report.json. Raw downloads are cached under
pipeline/data_pull_cache/statics/ (not committed).
"""
from __future__ import annotations

import glob
import json
import math
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
import zipfile

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PIPE = os.path.join(ROOT, "pipeline")
CACHE = os.path.join(PIPE, "data_pull_cache", "statics")
V3 = os.path.join(ROOT, "8-8-26 huge retrain", "dataset", "p2_processed_v3.parquet")
MONITOR_SITES = os.path.join(PIPE, "validation", "data", "monitor_sites.parquet")
TRACT_LOOKUP = os.path.join(ROOT, "backend", "static", "tract_lookup.parquet")
TRACT_POLYGONS = os.path.join(ROOT, "backend", "static", "texas_all_tracts.geojson")
REPORT = os.path.join(PIPE, "static_covariates.report.json")
BBOX = {"lat_min": 24.5, "lat_max": 38.0, "lon_min": -108.5, "lon_max": -92.0}   # Texas and its neighbours' edges

ETOPO = "global/ETOPO2022/60s/60s_surface_elev_netcdf/ETOPO_2022_v1_60s_N90W180_surface.nc"
ETOPO_HOST = "https://www.ngdc.noaa.gov/thredds"
TIGER_ROADS_URL = "https://www2.census.gov/geo/tiger/TIGER2023/PRISECROADS/tl_2023_{fips}_prisecroads.zip"
STATE_FIPS = ["48", "35", "40", "05", "22"]      # Texas, New Mexico, Oklahoma, Arkansas, Louisiana
NEI_YEAR = 2020
TERRAIN_TILE_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
TERRAIN_ZOOM = 9                 # 256-pixel tiles, about 265 m a pixel at 30 N
NLCD_WCS = "https://www.mrlc.gov/geoserver/mrlc_display/NLCD_2021_Impervious_L48/ows"
NLCD_COVERAGE = "mrlc_display__NLCD_2021_Impervious_L48"
IMPERV_STEP_M = 150.0            # the 30 m layer is sampled every 150 m (Web Mercator metres) ...
IMPERV_WINDOW = 7                # ... and 7 x 7 samples are averaged: about 1 km
IMPERV_TILE_PX = 2000            # samples per side of one request (300 km)
R_MERC = 6378137.0
ROAD_SAMPLE_KM = 0.1
KM_PER_DEG_LAT = 110.574
KM_PER_DEG_LON_EQ = 111.320
COLUMNS = ["st_elev", "st_road_km_1km", "st_road_km_5km", "st_nei_pm25_5km", "st_nei_pm25_20km",
           "st_pop_density", "st_imperv_1km"]


def _say(msg):
    print("[statics] " + msg, flush=True)


def _ssl():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _probe_download(url, dest, attempts=3):
    """Download url to dest. Returns (path or None, "ok" | "absent" | "error").
    A 403/404 is "absent" at once; never leaves a partial file."""
    if os.path.exists(dest):
        return dest, "ok"
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    req = urllib.request.Request(url, headers={"User-Agent": "static-layers-fetch/1.0"})
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=180, context=_ssl()) as r, open(tmp, "wb") as f:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
            os.replace(tmp, dest)
            return dest, "ok"
        except urllib.error.HTTPError as e:
            if os.path.exists(tmp):
                os.remove(tmp)
            if e.code in (400, 403, 404, 410):
                return None, "absent"
            time.sleep(10 * (attempt + 1))
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
            time.sleep(10 * (attempt + 1))
    return None, "error"


def _bilinear(axis_lat, axis_lon, z, qlat, qlon):
    """Bilinear sample of a regular grid z[lat, lon] at points (NaN off the grid)."""
    fi = np.interp(qlat, axis_lat, np.arange(len(axis_lat)), left=np.nan, right=np.nan)
    fj = np.interp(qlon, axis_lon, np.arange(len(axis_lon)), left=np.nan, right=np.nan)
    out = np.full(np.shape(qlat), np.nan)
    ok = np.isfinite(fi) & np.isfinite(fj)
    i0 = np.clip(np.floor(fi[ok]).astype(np.int64), 0, len(axis_lat) - 2)
    j0 = np.clip(np.floor(fj[ok]).astype(np.int64), 0, len(axis_lon) - 2)
    di, dj = fi[ok] - i0, fj[ok] - j0
    z = np.asarray(z, dtype=np.float64)
    out[ok] = (z[i0, j0] * (1 - di) * (1 - dj) + z[i0 + 1, j0] * di * (1 - dj)
               + z[i0, j0 + 1] * (1 - di) * dj + z[i0 + 1, j0 + 1] * di * dj)
    return out


def _km(lat, lon, lat0):
    """Equirectangular km coordinates around latitude lat0."""
    return np.column_stack([np.asarray(lon, float) * KM_PER_DEG_LON_EQ * math.cos(math.radians(lat0)),
                            np.asarray(lat, float) * KM_PER_DEG_LAT])


# ── elevation ────────────────────────────────────────────────────────────────
def _png(path):
    from PIL import Image
    with Image.open(path) as im:
        return im.mode, np.asarray(im)


def static_dem_tiles(qlat, qlon, zoom=TERRAIN_ZOOM):
    """st_elev from the public Terrain Tiles ("terrarium" encoding: metres =
    R * 256 + G + B / 256 - 32768), nearest pixel."""
    qlat, qlon = np.asarray(qlat, float), np.asarray(qlon, float)
    n = 2 ** zoom
    xt = (qlon + 180.0) / 360.0 * n
    yt = (1.0 - np.arcsinh(np.tan(np.radians(qlat))) / math.pi) / 2.0 * n
    tx, ty = np.floor(xt).astype(np.int64), np.floor(yt).astype(np.int64)
    px = np.clip(np.floor((xt - tx) * 256).astype(np.int64), 0, 255)
    py = np.clip(np.floor((yt - ty) * 256).astype(np.int64), 0, 255)
    out = np.full(len(qlat), np.nan)
    tiles = sorted(set(zip(tx.tolist(), ty.tolist())))
    failed = 0
    for x, y in tiles:
        dest = os.path.join(CACHE, "terrain_z%d" % zoom, "%d_%d.png" % (x, y))
        path, status = _probe_download(TERRAIN_TILE_URL.format(z=zoom, x=x, y=y), dest, attempts=3)
        if status != "ok":
            failed += 1
            continue
        mode, a = _png(path)
        if a.ndim != 3 or a.shape[2] < 3:
            raise RuntimeError("terrain tile %s is not an RGB image (%s)" % (dest, mode))
        elev = a[:, :, 0].astype(np.float64) * 256.0 + a[:, :, 1] + a[:, :, 2] / 256.0 - 32768.0
        m = (tx == x) & (ty == y)
        out[m] = elev[py[m], px[m]]
    if failed > 0.02 * len(tiles):
        raise RuntimeError("%d of %d terrain tiles could not be downloaded" % (failed, len(tiles)))
    return out, {"source": "Terrain Tiles on AWS Open Data (terrarium encoding; built from 3DEP, SRTM, "
                           "GMTED2010 and ETOPO1), zoom %d" % zoom,
                 "url_pattern": TERRAIN_TILE_URL, "tiles_read": len(tiles) - failed, "tiles_failed": failed,
                 "read_as": "nearest pixel, about %d m" % round(156543.03 * math.cos(math.radians(31.0)) / n)}


def static_dem(qlat, qlon):
    """st_elev: Terrain Tiles; ETOPO 2022 if the tiles cannot be read."""
    try:
        return static_dem_tiles(qlat, qlon)
    except Exception as e:
        _say("dem: terrain tiles failed (%s), trying ETOPO 2022" % str(e)[:120])
        return static_dem_etopo(qlat, qlon)


def static_dem_etopo(qlat, qlon):
    """st_elev: ETOPO 2022 (60 arc-second) surface elevation in m, bilinear."""
    from netCDF4 import Dataset
    sub = os.path.join(CACHE, "etopo2022_60s_bbox.nc")
    if not os.path.exists(sub):
        url = ("%s/ncss/grid/%s?var=z&north=%g&south=%g&west=%g&east=%g&horizStride=1&accept=netcdf4"
               % (ETOPO_HOST, ETOPO, BBOX["lat_max"], BBOX["lat_min"], BBOX["lon_min"], BBOX["lon_max"]))
        path, status = _probe_download(url, sub, attempts=2)
        source = "bounding-box subset (THREDDS NetCDF Subset Service)"
        if status != "ok":
            _say("dem: subset service %s, downloading the global 60s file instead" % status)
            path, status = _probe_download("%s/fileServer/%s" % (ETOPO_HOST, ETOPO),
                                           os.path.join(CACHE, os.path.basename(ETOPO)), attempts=2)
            source = "global file"
            if status != "ok":
                raise RuntimeError("no ETOPO file could be downloaded (%s)" % status)
    else:
        path, source = sub, "bounding-box subset (cached)"
    ds = Dataset(path)
    try:
        vlat = next(ds.variables[n] for n in ("lat", "latitude", "y") if n in ds.variables)
        vlon = next(ds.variables[n] for n in ("lon", "longitude", "x") if n in ds.variables)
        vz = next(ds.variables[n] for n in ("z", "elevation", "Band1") if n in ds.variables)
        glat, glon = np.asarray(vlat[:], float), np.asarray(vlon[:], float)
        flip = bool(len(glat) > 1 and glat[0] > glat[-1])
        alat = glat[::-1] if flip else glat
        i0 = max(0, int(np.searchsorted(alat, BBOX["lat_min"] - 0.1)) - 1)
        i1 = min(len(alat), int(np.searchsorted(alat, BBOX["lat_max"] + 0.1)) + 1)
        j0 = max(0, int(np.searchsorted(glon, BBOX["lon_min"] - 0.1)) - 1)
        j1 = min(len(glon), int(np.searchsorted(glon, BBOX["lon_max"] + 0.1)) + 1)
        zi0, zi1 = (len(alat) - i1, len(alat) - i0) if flip else (i0, i1)
        z = np.asarray(vz[..., zi0:zi1, j0:j1], dtype=np.float64)
        z = np.ma.filled(z.reshape(z.shape[-2:]), np.nan)
        if flip:
            z = z[::-1, :]
    finally:
        ds.close()
    elev = _bilinear(alat[i0:i1], glon[j0:j1], z, qlat, qlon)
    return elev, {"source": "NOAA NCEI ETOPO 2022, 60 arc-second surface elevation", "read_as": source}


# ── roads ────────────────────────────────────────────────────────────────────
def road_samples():
    """Every primary/secondary road polyline resampled about every 100 m:
    (lat, lon, km carried by each sample)."""
    import shapefile as pyshp
    slat, slon, sw, got = [], [], [], []
    for fips in STATE_FIPS:
        stem = "tl_2023_%s_prisecroads" % fips
        zp, status = _probe_download(TIGER_ROADS_URL.format(fips=fips), os.path.join(CACHE, stem + ".zip"))
        if status != "ok":
            if fips == "48":
                raise RuntimeError("TIGER roads download %s for Texas" % status)
            _say("roads: state %s %s (points near that border will undercount)" % (fips, status))
            continue
        exdir = os.path.join(CACHE, stem)
        if not os.path.isdir(exdir):
            with zipfile.ZipFile(zp) as zf:
                zf.extractall(exdir + ".tmp")
            os.replace(exdir + ".tmp", exdir)
        shp = glob.glob(os.path.join(exdir, "*.shp"))
        if not shp:
            raise RuntimeError("no .shp in the TIGER zip for state %s" % fips)
        rd = pyshp.Reader(shp[0])
        for shape in rd.iterShapes():
            xy = np.asarray(shape.points, dtype=np.float64)
            if len(xy) < 2:
                continue
            parts = list(shape.parts) + [len(xy)]
            for a, b in zip(parts[:-1], parts[1:]):
                p = xy[a:b]
                if len(p) < 2:
                    continue
                lon0, lat0, lon1, lat1 = p[:-1, 0], p[:-1, 1], p[1:, 0], p[1:, 1]
                latm = 0.5 * (lat0 + lat1)
                seg = np.hypot((lon1 - lon0) * KM_PER_DEG_LON_EQ * np.cos(np.radians(latm)),
                               (lat1 - lat0) * KM_PER_DEG_LAT)
                n = np.maximum(1, np.ceil(seg / ROAD_SAMPLE_KM).astype(np.int64))
                reps = np.repeat(np.arange(len(seg)), n)
                offs = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
                frac = (offs + 0.5) / np.repeat(n, n)
                slat.append(lat0[reps] + (lat1 - lat0)[reps] * frac)
                slon.append(lon0[reps] + (lon1 - lon0)[reps] * frac)
                sw.append(np.repeat(seg / n, n))
        rd.close()
        got.append(fips)
    return np.concatenate(slat), np.concatenate(slon), np.concatenate(sw), got


def static_roads(qlat, qlon):
    """(km of road within 1 km, within 5 km) of each point."""
    from scipy.spatial import cKDTree
    slat, slon, sw, got = road_samples()
    lat0 = float(np.mean(qlat))
    tree = cKDTree(_km(slat, slon, lat0))
    q = _km(qlat, qlon, lat0)
    out = []
    for radius in (1.0, 5.0):
        hits = tree.query_ball_point(q, r=radius)
        out.append(np.array([sw[h].sum() if len(h) else 0.0 for h in hits]))
    return out[0], out[1], {"source": "US Census TIGER/Line 2023 primary and secondary roads",
                            "states": got, "km_of_road_read": float(sw.sum()),
                            "method": "polylines resampled every 100 m; length summed inside a circle"}


# ── NEI point emissions ──────────────────────────────────────────────────────
def _nei_columns(cols):
    low = {c.strip().lower(): c for c in cols}

    def pick(cands):
        for c in cands:
            if c in low:
                return low[c]
        return None
    return {"lat": pick(["site latitude", "latitude msr", "latitude", "lat"]),
            "lon": pick(["site longitude", "longitude msr", "longitude", "lon"]),
            "poll": pick(["pollutant code", "pollutant cd", "pollutant"]),
            "emis": pick(["total emissions", "emissions", "total emissions (tons)"]),
            "uom": pick(["emissions uom", "uom", "emissions unit of measure"])}


def nei_facilities(year=NEI_YEAR):
    """Facility PM25-PRI short tons at (lat, lon) for one NEI year, inside BBOX."""
    urls = ["https://gaftp.epa.gov/air/nei/%d/data_summaries/Facility%%20Level%%20by%%20Pollutant.zip" % year,
            "https://gaftp.epa.gov/air/nei/%d/data_summaries/%dnei_facility_level_by_pollutant.zip" % (year, year)]
    zp, used = None, None
    for url in urls:
        dest = os.path.join(CACHE, "nei_%d_" % year + os.path.basename(url).replace("%20", "_"))
        zp, status = _probe_download(url, dest, attempts=2)
        if status == "ok":
            used = url
            break
        _say("nei %d: %s %s" % (year, url.rsplit("/", 1)[-1], status))
        zp = None
    if zp is None:
        raise RuntimeError("no NEI %d facility summary could be downloaded" % year)
    acc, dropped = {}, 0
    with zipfile.ZipFile(zp) as zf:
        members = [n for n in zf.namelist() if n.lower().endswith(".csv")]
        if not members:
            raise RuntimeError("NEI %d zip has no csv" % year)
        for name in members:
            with zf.open(name) as fh:
                head = pd.read_csv(fh, nrows=0)
            cols = _nei_columns(head.columns)
            if not all(cols[k] for k in ("lat", "lon", "poll", "emis")):
                continue
            use = [v for v in cols.values() if v]
            rows = 0
            with zf.open(name) as fh:
                for c in pd.read_csv(fh, usecols=use, chunksize=250_000, low_memory=False):
                    c = c[c[cols["poll"]].astype(str).str.strip().str.upper() == "PM25-PRI"]
                    if not len(c):
                        continue
                    lat = pd.to_numeric(c[cols["lat"]], errors="coerce")
                    lon = pd.to_numeric(c[cols["lon"]], errors="coerce")
                    emis = pd.to_numeric(c[cols["emis"]], errors="coerce")
                    if cols["uom"]:
                        uom = c[cols["uom"]].astype(str).str.strip().str.upper()
                        bad = ~uom.isin(["TON", "TONS"]) & ~(uom == "LB")
                        dropped += int(bad.sum())           # unknown units are dropped, never assumed
                        emis = emis.where(~bad)
                        emis = emis.where(uom != "LB", emis / 2000.0)
                    keep = (np.isfinite(lat) & np.isfinite(lon) & np.isfinite(emis)
                            & (lat >= BBOX["lat_min"]) & (lat <= BBOX["lat_max"])
                            & (lon >= BBOX["lon_min"]) & (lon <= BBOX["lon_max"]))
                    rows += int(keep.sum())
                    for la, lo, em in zip(lat[keep], lon[keep], emis[keep]):
                        key = (round(float(la), 5), round(float(lo), 5))
                        acc[key] = acc.get(key, 0.0) + float(em)
            if rows:
                break                                       # first member that has facilities wins
    if not acc:
        raise RuntimeError("NEI %d: no PM25-PRI facilities parsed" % year)
    pts = np.asarray(list(acc.keys()), float)
    tons = np.asarray(list(acc.values()), float)
    return pts, tons, {"source": "EPA National Emissions Inventory %d, facility-level summary, pollutant PM25-PRI" % year,
                       "url": used, "facility_points_in_bbox": int(len(tons)), "short_tons_in_bbox": float(tons.sum()),
                       "rows_dropped_unknown_units": dropped}


def static_nei(qlat, qlon):
    """(tons within 5 km, tons within 20 km). Zero means no facility in range."""
    from scipy.spatial import cKDTree
    pts, tons, info = nei_facilities()
    lat0 = float(np.mean(qlat))
    tree = cKDTree(_km(pts[:, 0], pts[:, 1], lat0))
    q = _km(qlat, qlon, lat0)
    out = []
    for radius in (5.0, 20.0):
        hits = tree.query_ball_point(q, r=radius)
        out.append(np.array([tons[h].sum() if len(h) else 0.0 for h in hits]))
    return out[0], out[1], info


# ── population density ───────────────────────────────────────────────────────
def static_pop(qlat, qlon):
    """People per km2 of the Texas census tract each point falls in (NaN
    outside Texas). Population is the tract count in backend/static/
    tract_lookup.parquet; area is the geodesic area of the tract polygon."""
    import shapely
    from pyproj import Geod
    from shapely.geometry import shape
    geod = Geod(ellps="WGS84")
    gj = json.load(open(TRACT_POLYGONS))
    look = pd.read_parquet(TRACT_LOOKUP, columns=["GEOID", "POPULATION"])
    pop = dict(zip(look["GEOID"].astype(str), pd.to_numeric(look["POPULATION"], errors="coerce")))
    geoms, dens = [], []
    for f in gj["features"]:
        g = shape(f["geometry"])
        area_km2 = abs(geod.geometry_area_perimeter(g)[0]) / 1e6
        p = pop.get(str(f["properties"]["GEOID"]))
        geoms.append(g)
        dens.append(p / area_km2 if p is not None and np.isfinite(p) and area_km2 > 0 else np.nan)
    tree = shapely.STRtree(geoms)
    pts = shapely.points(np.asarray(qlon, float), np.asarray(qlat, float))
    pi, gi = tree.query(pts, predicate="within")
    out = np.full(len(pts), np.nan)
    out[pi] = np.asarray(dens)[gi]
    return out, {"source": "tract population (backend/static/tract_lookup.parquet, POPULATION) over the "
                           "geodesic area of the tract polygon (backend/static/texas_all_tracts.geojson)",
                 "tracts": int(len(geoms)), "points_inside_a_texas_tract": int(len(np.unique(pi)))}


# ── impervious surface ───────────────────────────────────────────────────────
def _merc(lat, lon):
    """Web Mercator metres (EPSG:3857), the projection the MRLC service serves."""
    lat, lon = np.asarray(lat, float), np.asarray(lon, float)
    return R_MERC * np.radians(lon), R_MERC * np.arcsinh(np.tan(np.radians(lat)))


def _wcs_samples(x0, x1, y0, y1, dest, step_m=IMPERV_STEP_M):
    """One request to the MRLC coverage service: the 30 m impervious layer
    sampled every step_m metres (nearest cell) inside the box. Returns a uint8
    array, north row first, or None if the service has nothing there.
    PNG is used because this server cannot write a GeoTIFF in its own
    projection; the palette index of the PNG is the percent value."""
    scale = 30.0 / step_m
    url = ("%s?service=WCS&version=2.0.1&request=GetCoverage&coverageId=%s"
           "&subset=X(%d,%d)&subset=Y(%d,%d)&format=image/png" % (NLCD_WCS, NLCD_COVERAGE, x0, x1, y0, y1))
    if scale != 1.0:
        url += "&scalefactor=%g" % scale
    path, status = _probe_download(url, dest, attempts=3)
    if status != "ok":
        return None
    try:
        mode, a = _png(path)
    except Exception:
        os.remove(path)           # an error document, not an image
        return None
    if mode not in ("P", "L"):
        raise RuntimeError("the MRLC service returned a %s image; expected raw percent values" % mode)
    return a


def static_imperv(qlat, qlon):
    """st_imperv_1km: NLCD 2021 impervious surface (percent) averaged over
    IMPERV_WINDOW x IMPERV_WINDOW samples taken every IMPERV_STEP_M metres
    around each point, about 1 km on a side. Cells the layer does not cover
    (water outside the US, Mexico) are left out of the mean; a point with no
    covered cell gets NaN."""
    qx, qy = _merc(qlat, qlon)
    step, tile = IMPERV_STEP_M, IMPERV_TILE_PX
    X0 = math.floor(_merc(BBOX["lat_min"], BBOX["lon_min"])[0] / (step * tile)) * step * tile
    Y1 = math.ceil(_merc(BBOX["lat_max"], BBOX["lon_max"])[1] / (step * tile)) * step * tile
    gc = np.floor((qx - X0) / step).astype(np.int64)          # global sample column
    gr = np.floor((Y1 - qy) / step).astype(np.int64)          # global sample row (north = 0)
    half = IMPERV_WINDOW // 2
    need = set()
    for dr in (-half, half):
        for dc in (-half, half):
            need |= set(zip(((gr + dr) // tile).tolist(), ((gc + dc) // tile).tolist()))
    tiles, missing = {}, 0
    for tr, tc in sorted(need):
        x0, y1 = X0 + tc * tile * step, Y1 - tr * tile * step
        dest = os.path.join(CACHE, "nlcd2021_imperv_%dm" % step, "r%d_c%d.png" % (tr, tc))
        a = _wcs_samples(int(x0), int(x0 + tile * step), int(y1 - tile * step), int(y1), dest)
        if a is None:
            missing += 1
            continue
        if abs(a.shape[0] - tile) > 2 or abs(a.shape[1] - tile) > 2:
            raise RuntimeError("tile r%d c%d came back %s, expected about %d x %d" % (tr, tc, a.shape, tile, tile))
        full = np.full((tile, tile), 255, np.uint8)             # 255 = not covered
        h, w = min(tile, a.shape[0]), min(tile, a.shape[1])
        full[:h, :w] = a[:h, :w]
        tiles[(tr, tc)] = full
    if not tiles:
        raise RuntimeError("the MRLC coverage service returned no tile")
    out = np.full(len(qlat), np.nan)
    offs = np.arange(-half, half + 1)
    for i in range(len(qlat)):
        vals = []
        for dr in offs:
            r = gr[i] + dr
            for dc in offs:
                c = gc[i] + dc
                t = tiles.get((r // tile, c // tile))
                if t is not None:
                    v = t[r % tile, c % tile]
                    if v <= 100:
                        vals.append(v)
        if len(vals) >= (IMPERV_WINDOW ** 2) // 4:
            out[i] = float(np.mean(vals))
    info = {"source": "USGS NLCD 2021 impervious surface (30 m), MRLC web coverage service",
            "service": NLCD_WCS, "coverage": NLCD_COVERAGE,
            "read_as": "nearest 30 m cell every %g m (Web Mercator), mean of %d x %d samples around the point"
                       % (step, IMPERV_WINDOW, IMPERV_WINDOW),
            "requests": len(tiles), "requests_with_no_data": missing}
    info["self_check"] = _imperv_self_check(tiles, X0, Y1)
    return out, info


def _imperv_self_check(tiles, X0, Y1):
    """Compare the sampled 1 km means with true block means of the full 30 m
    layer on one 30 km window over Dallas (one extra request)."""
    x0, x1, y0, y1 = -10790000, -10760000, 3855000, 3885000
    dest = os.path.join(CACHE, "nlcd2021_imperv_selfcheck_native_dallas.png")
    try:
        native = _wcs_samples(x0, x1, y0, y1, dest, step_m=30.0)
        if native is None:
            return {"skipped": "native window not available"}
        native = native.astype(float)
        k = int(round(IMPERV_STEP_M / 30.0)) * IMPERV_WINDOW          # native cells per window side
        truth, mine = [], []
        step, tile, half = IMPERV_STEP_M, IMPERV_TILE_PX, IMPERV_WINDOW // 2
        for r0 in range(0, native.shape[0] - k + 1, k):
            for c0 in range(0, native.shape[1] - k + 1, k):
                block = native[r0:r0 + k, c0:c0 + k]
                block = block[block <= 100]
                if not len(block):
                    continue
                cx, cy = x0 + (c0 + k / 2.0) * 30.0, y1 - (r0 + k / 2.0) * 30.0
                gc, gr = int(math.floor((cx - X0) / step)), int(math.floor((Y1 - cy) / step))
                vals = []
                for dr in range(-half, half + 1):
                    for dc in range(-half, half + 1):
                        t = tiles.get(((gr + dr) // tile, (gc + dc) // tile))
                        if t is not None and t[(gr + dr) % tile, (gc + dc) % tile] <= 100:
                            vals.append(t[(gr + dr) % tile, (gc + dc) % tile])
                if vals:
                    truth.append(block.mean())
                    mine.append(np.mean(vals))
        truth, mine = np.asarray(truth), np.asarray(mine)
        if len(truth) < 20:
            return {"skipped": "too few windows"}
        return {"where": "30 km window over Dallas", "windows": int(len(truth)),
                "correlation_with_full_resolution_block_mean": float(np.corrcoef(truth, mine)[0, 1]),
                "mean_abs_difference_percent_points": float(np.abs(truth - mine).mean()),
                "sd_of_block_means_percent_points": float(truth.std())}
    except Exception as e:
        return {"skipped": "%s: %s" % (type(e).__name__, str(e)[:160])}


# ── assembling ───────────────────────────────────────────────────────────────
def build(points: pd.DataFrame):
    """points: point_id, latitude, longitude. Returns (frame, per-source info)."""
    qlat, qlon = points["latitude"].to_numpy(float), points["longitude"].to_numpy(float)
    out = points[["point_id", "latitude", "longitude"]].copy()
    info = {}

    def attempt(name, fn):
        try:
            return fn()
        except Exception as e:      # a source that fails leaves its columns absent
            info[name] = {"failed": "%s: %s" % (type(e).__name__, str(e)[:300])}
            _say("%s: SKIPPED (%s)" % (name, info[name]["failed"][:160]))
            return None
    r = attempt("elevation", lambda: static_dem(qlat, qlon))
    if r:
        out["st_elev"], info["elevation"] = r
    r = attempt("roads", lambda: static_roads(qlat, qlon))
    if r:
        out["st_road_km_1km"], out["st_road_km_5km"], info["roads"] = r
    r = attempt("nei", lambda: static_nei(qlat, qlon))
    if r:
        out["st_nei_pm25_5km"], out["st_nei_pm25_20km"], info["nei"] = r
    r = attempt("population", lambda: static_pop(qlat, qlon))
    if r:
        out["st_pop_density"], info["population"] = r
    r = attempt("impervious", lambda: static_imperv(qlat, qlon))
    if r:
        out["st_imperv_1km"], info["impervious"] = r
    return out, info


def point_sets():
    v3 = pd.read_parquet(V3, columns=["sensor_id", "latitude", "longitude"]).drop_duplicates("sensor_id")
    sets = {"sensors": v3.rename(columns={"sensor_id": "point_id"})}
    if os.path.exists(MONITOR_SITES):
        sets["monitors"] = pd.read_parquet(MONITOR_SITES)
    t = pd.read_parquet(TRACT_LOOKUP, columns=["GEOID", "lat", "lon"])
    sets["tracts"] = t.rename(columns={"GEOID": "point_id", "lat": "latitude", "lon": "longitude"})
    return sets


def main():
    os.makedirs(CACHE, exist_ok=True)
    sets = point_sets()
    allp = pd.concat([s.assign(_set=k, point_id=s["point_id"].astype(str)) for k, s in sets.items()], ignore_index=True)
    frame, info = build(allp)
    frame["_set"] = allp["_set"].to_numpy()
    rep = {"written_by": "pipeline/static_features.py",
           "ported_from": "shared-skies-aqnet research/aqnet2/fetchers2.py at commit d7fd9ae (retired repo)",
           "sources": info, "sets": {}}
    for k in sets:
        part = frame[frame["_set"] == k].drop(columns="_set").reset_index(drop=True)
        dest = os.path.join(PIPE, "static_covariates_%s.parquet" % k)
        part.to_parquet(dest, index=False)
        cols = [c for c in COLUMNS if c in part.columns]
        rep["sets"][k] = {"file": os.path.relpath(dest, ROOT), "points": int(len(part)),
                          "columns": {c: {"finite": int(np.isfinite(part[c]).sum()),
                                          "median": float(np.nanmedian(part[c])) if np.isfinite(part[c]).any() else None,
                                          "p95": float(np.nanpercentile(part[c], 95)) if np.isfinite(part[c]).any() else None}
                                      for c in cols},
                          "columns_missing": [c for c in COLUMNS if c not in part.columns]}
        _say("%s: %d points, columns %s" % (k, len(part), cols))
    with open(REPORT, "w") as f:
        json.dump(rep, f, indent=2)
    _say("wrote " + os.path.relpath(REPORT, ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
