"""Smoke and aerosol inputs for the repaired training table.

The August table (8-8-26 huge retrain/dataset/p2_processed_v3.parquet) has 499
sensors through 2026-08-07, but the two covariate files in this repo stop at
the May pull: pipeline/hms_smoke_by_sensor.parquet covers 467 sensors through
2026-05-01 and pipeline/airquality_by_cell.parquet covers 108 cells through
2026-05-01. (The August retrain extended both on PACE and the extended files
never came back.) A table built from v3 with those files would silently give
"no smoke" and a median aerosol value to 32 sensors and to every row after
2026-05-01. This script rebuilds both inputs for every point and day asked
for, with the production code path, and writes NEW files:

    pipeline/hms_smoke_by_sensor_v4.parquet   [sensor_id, date, hms_smoke]
    pipeline/airquality_by_cell_v4.parquet    [cell_lat, cell_lon, date, aod, cams_pm25]
    pipeline/covariates_v4.report.json        counts and the agreement with the old files

The old files are not touched.

  * Smoke: NOAA HMS daily polygons, point in polygon with the same helpers the
    live server uses (backend/hms.py), exactly as pipeline/10_build_hms_history.py.
    A day whose shapefile is missing counts as no smoke, as in production; the
    report says how many such days there are.
  * Aerosol: CAMS aerosol optical depth and PM2.5 from the Open-Meteo
    air-quality archive on the 0.5 degree grid the live server uses, hourly
    values averaged to plain UTC days, exactly as pipeline/11_pull_airquality.py.
    The archive starts 2022-08-03; earlier days stay missing.

The air-quality API has its own quota, separate from the weather archive
(measured 2026-12-19: X-RateLimit-Remaining was 599 of 600 while the weather
pull was running).

Usage (from the repo root):
    python pipeline/extend_covariates.py                      # sensors of the v3 table
    python pipeline/extend_covariates.py --points FILE.parquet --tag monitors
        # any other points: FILE has columns point_id, latitude, longitude and
        # optionally date; writes hms_smoke_by_<tag>.parquet and adds the cells
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "pipeline"))

from pull_weather_openmeteo import SSL_CONTEXT, SOURCE_TABLE  # noqa: E402

PIPE = os.path.join(ROOT, "pipeline")
HMS_CACHE = os.path.join(PIPE, "data_pull_cache", "hms")
CAMS_CACHE = os.path.join(PIPE, "data_pull_cache", "cams_cells")
HMS_OLD = os.path.join(PIPE, "hms_smoke_by_sensor.parquet")
AQ_OLD = os.path.join(PIPE, "airquality_by_cell.parquet")
HMS_NEW = os.path.join(PIPE, "hms_smoke_by_sensor_v4.parquet")
AQ_NEW = os.path.join(PIPE, "airquality_by_cell_v4.parquet")
REPORT = os.path.join(PIPE, "covariates_v4.report.json")

AQ_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
AQ_START = "2022-08-03"
AQ_HOURLY = "aerosol_optical_depth,pm2_5"
GRID_DEG = 0.5
MINUTE_BUDGET = 400.0       # of 600 a minute on the air-quality API


# ── smoke ────────────────────────────────────────────────────────────────────
def hms_cache_path(label: str) -> str:
    d = os.path.join(HMS_CACHE, label[:4])
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "hms_smoke%s.zip" % label)


def hms_download(label: str) -> str:
    """Fetch one day's shapefile zip into the cache (same layout and
    empty-file marker for a missing day as pipeline/10_build_hms_history.py)."""
    from backend.hms import HMS_BASE_URL
    cp = hms_cache_path(label)
    if os.path.exists(cp):
        return "cached"
    url = "%s/%s/%s/hms_smoke%s.zip" % (HMS_BASE_URL, label[:4], label[4:6], label)
    req = urllib.request.Request(url, headers={"User-Agent": "shared-skies-training-table"})
    try:
        with urllib.request.urlopen(req, timeout=60, context=SSL_CONTEXT) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            with open(cp, "wb") as f:
                f.write(b"")
            return "missing"
        return "error"
    except Exception:
        return "error"
    with open(cp, "wb") as f:
        f.write(body)
    return "ok" if body else "missing"


def _hms_one_day(args):
    """(label, lons, lats) -> (label, status, {point index: tier})."""
    label, lons, lats = args
    from backend.hms import parse_hms_zip, build_density_polygons, smoke_density_at
    cp = hms_cache_path(label)
    if not os.path.exists(cp):
        return label, "not_downloaded", {}
    with open(cp, "rb") as f:
        zb = f.read()
    if not zb:
        return label, "no_file_that_day", {}
    try:
        polys = build_density_polygons(parse_hms_zip(zb, label))
    except Exception:
        return label, "unreadable", {}
    if not polys:
        return label, "no_polygons_near_texas", {}
    out = {}
    for i, (lon, lat) in enumerate(zip(lons, lats)):
        v = smoke_density_at(polys, float(lon), float(lat))
        if v > 0:
            out[i] = v
    return label, "ok", out


def hms_for_points(ids, lats, lons, dates, workers=8):
    """Smoke tier (1 to 3) for every point on every date; tier 0 rows are
    omitted, as in the production file. Returns (frame, day status counts)."""
    labels = [pd.Timestamp(d).strftime("%Y%m%d") for d in dates]
    with ThreadPoolExecutor(max_workers=12) as ex:
        dl = list(ex.map(hms_download, labels))
    dl_counts = pd.Series(dl).value_counts().to_dict()
    if dl_counts.get("error", 0):
        raise SystemExit("HMS download errors on %d days; rerun" % dl_counts["error"])
    jobs = [(lbl, np.asarray(lons, float), np.asarray(lats, float)) for lbl in labels]
    rows, status = [], {}
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for k, (label, st, found) in enumerate(ex.map(_hms_one_day, jobs, chunksize=20)):
            status[st] = status.get(st, 0) + 1
            d = pd.Timestamp(label)
            rows.extend((ids[i], d, v) for i, v in found.items())
            if (k + 1) % 500 == 0:
                print("[smoke] %d/%d days" % (k + 1, len(labels)), flush=True)
    out = pd.DataFrame(rows, columns=["sensor_id", "date", "hms_smoke"])
    out["hms_smoke"] = out["hms_smoke"].astype("int8")
    return out, {"download": dl_counts, "days": status}


# ── aerosol ──────────────────────────────────────────────────────────────────
def cells_of(lat, lon) -> pd.DataFrame:
    """The 0.5 degree cell of each point, with the rounding training uses."""
    lat = pd.Series(np.asarray(lat, float))
    lon = pd.Series(np.asarray(lon, float))
    return pd.DataFrame({"cell_lat": (lat / GRID_DEG).round() * GRID_DEG,
                         "cell_lon": (lon / GRID_DEG).round() * GRID_DEG})


def cams_cell(cell_lat: float, cell_lon: float, end: str, spent: list) -> pd.DataFrame:
    """Daily aod and cams_pm25 for one cell, AQ_START..end, cached."""
    os.makedirs(CAMS_CACHE, exist_ok=True)
    cache = os.path.join(CAMS_CACHE, "cams_%.1f_%.1f_%s.json" % (cell_lat, cell_lon, end))
    if os.path.exists(cache):
        with open(cache) as f:
            j = json.load(f)
    else:
        params = urllib.parse.urlencode({
            "latitude": "%.4f" % cell_lat, "longitude": "%.4f" % cell_lon,
            "hourly": AQ_HOURLY, "start_date": AQ_START, "end_date": end, "timezone": "UTC"})
        days = (pd.Timestamp(end) - pd.Timestamp(AQ_START)).days + 1
        est = max(days / 14.0, 1.0) * (len(AQ_HOURLY.split(",")) / 10.0)
        j = None
        for attempt in range(6):
            while True:
                now = time.time()
                spent[:] = [(t, c) for t, c in spent if now - t < 60]
                if sum(c for _, c in spent) + est <= MINUTE_BUDGET:
                    break
                time.sleep(3)
            req = urllib.request.Request(AQ_URL + "?" + params,
                                         headers={"User-Agent": "shared-skies-training-table"})
            try:
                with urllib.request.urlopen(req, timeout=180, context=SSL_CONTEXT) as r:
                    cost = float(r.headers.get("X-RateLimit-Cost") or est)
                    spent.append((time.time(), cost))
                    j = json.loads(r.read())
                if "hourly" in j:
                    j["_cost"] = cost
                    break
                reason = str(j.get("reason", ""))
            except urllib.error.HTTPError as e:
                reason = "HTTP %d %s" % (e.code, e.read().decode("utf-8", "replace")[:200])
                spent.append((time.time(), est))
            except Exception as e:
                reason = "%s: %s" % (type(e).__name__, e)
            j = None
            print("  cams %.1f,%.1f attempt %d failed: %s" % (cell_lat, cell_lon, attempt + 1, reason[:160]),
                  flush=True)
            time.sleep(65 if "limit" in reason.lower() else 10)
        if j is None:
            raise SystemExit("CAMS pull failed for cell %.1f,%.1f" % (cell_lat, cell_lon))
        tmp = cache + ".tmp"
        with open(tmp, "w") as f:
            json.dump(j, f)
        os.replace(tmp, cache)
    h = j["hourly"]
    t = pd.to_datetime(h["time"])
    out = pd.DataFrame({"aod": h["aerosol_optical_depth"], "cams_pm25": h["pm2_5"]}, index=t).astype(float)
    out = out.groupby(out.index.normalize()).mean().reset_index().rename(columns={"index": "date"})
    out.insert(0, "cell_lon", cell_lon)
    out.insert(0, "cell_lat", cell_lat)
    return out


def cams_for_cells(cells: pd.DataFrame, end: str) -> pd.DataFrame:
    spent, parts = [], []
    cells = cells.drop_duplicates().sort_values(["cell_lat", "cell_lon"]).reset_index(drop=True)
    for k, r in cells.iterrows():
        parts.append(cams_cell(float(r.cell_lat), float(r.cell_lon), end, spent))
        if (k + 1) % 20 == 0:
            print("[cams] %d/%d cells" % (k + 1, len(cells)), flush=True)
    out = pd.concat(parts, ignore_index=True)
    out["date"] = pd.to_datetime(out["date"]).dt.normalize()
    return out


# ── main ─────────────────────────────────────────────────────────────────────
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--points", help="parquet with point_id, latitude, longitude[, date]")
    ap.add_argument("--tag", help="name for --points outputs, e.g. monitors")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    v3 = pd.read_parquet(SOURCE_TABLE, columns=["sensor_id", "date", "latitude", "longitude"])
    v3["date"] = pd.to_datetime(v3["date"]).dt.normalize()
    end = v3["date"].max().strftime("%Y-%m-%d")

    if args.points:
        if not args.tag:
            raise SystemExit("--points needs --tag")
        pts = pd.read_parquet(args.points)
        p = pts.drop_duplicates("point_id")
        dates = (sorted(pd.to_datetime(pts["date"]).dt.normalize().unique()) if "date" in pts.columns
                 else sorted(v3["date"].unique()))
        hms, st = hms_for_points(p["point_id"].astype(str).to_numpy(), p["latitude"].to_numpy(),
                                 p["longitude"].to_numpy(), dates, args.workers)
        hms = hms.rename(columns={"sensor_id": "point_id"})
        out_h = os.path.join(PIPE, "hms_smoke_by_%s.parquet" % args.tag)
        hms.to_parquet(out_h, index=False)
        cells = cells_of(p["latitude"], p["longitude"])
        have = pd.read_parquet(AQ_NEW) if os.path.exists(AQ_NEW) else None
        if have is not None:
            known = set(zip(have.cell_lat.round(2), have.cell_lon.round(2)))
            new_cells = cells[[(a, b) not in known for a, b in zip(cells.cell_lat.round(2),
                                                                   cells.cell_lon.round(2))]]
        else:
            new_cells = cells
        n_new = len(new_cells.drop_duplicates())
        if n_new:
            aq = cams_for_cells(new_cells, end)
            aq = pd.concat([have, aq], ignore_index=True) if have is not None else aq
            aq.to_parquet(AQ_NEW, index=False)
        rep = {"written_by": "pipeline/extend_covariates.py --points", "tag": args.tag,
               "points": int(len(p)), "days": int(len(dates)), "smoke_rows_nonzero": int(len(hms)),
               "smoke_day_status": st, "cells_added": int(n_new)}
        with open(os.path.join(PIPE, "covariates_%s.report.json" % args.tag), "w") as f:
            json.dump(rep, f, indent=2)
        print(json.dumps(rep, indent=2))
        return

    sensors = v3.drop_duplicates("sensor_id").sort_values("sensor_id")
    ids = sensors["sensor_id"].astype(str).to_numpy()
    dates = sorted(v3["date"].unique())
    print("[smoke] %d sensors x %d days" % (len(ids), len(dates)), flush=True)
    hms, st = hms_for_points(ids, sensors["latitude"].to_numpy(), sensors["longitude"].to_numpy(),
                             dates, args.workers)
    # keep only sensor-days that exist in the table (the production file does the same)
    keys = v3.assign(sensor_id=v3["sensor_id"].astype(str))[["sensor_id", "date"]]
    hms = hms.merge(keys, on=["sensor_id", "date"], how="inner")
    hms.to_parquet(HMS_NEW, index=False)

    cells = cells_of(sensors["latitude"], sensors["longitude"])
    print("[cams] %d cells, %s..%s" % (len(cells.drop_duplicates()), AQ_START, end), flush=True)
    aq = cams_for_cells(cells, end)
    if os.path.exists(AQ_NEW):  # keep cells added earlier for other points
        prev = pd.read_parquet(AQ_NEW)
        k_new = set(zip(aq.cell_lat.round(2), aq.cell_lon.round(2)))
        prev = prev[[(a, b) not in k_new for a, b in zip(prev.cell_lat.round(2), prev.cell_lon.round(2))]]
        aq = pd.concat([aq, prev], ignore_index=True)
    aq.to_parquet(AQ_NEW, index=False)

    # agreement with the old files where they overlap
    rep = {"written_by": "pipeline/extend_covariates.py", "table": os.path.relpath(SOURCE_TABLE, ROOT),
           "sensors": int(len(ids)), "days": int(len(dates)), "end_date": end,
           "smoke": {"rows_nonzero": int(len(hms)), "day_status": st,
                     "tiers": {str(k): int(v) for k, v in hms.hms_smoke.value_counts().sort_index().items()}},
           "aerosol": {"cells": int(len(cells.drop_duplicates())), "rows": int(len(aq)),
                       "first_day": str(aq.date.min().date()), "last_day": str(aq.date.max().date())}}
    old = pd.read_parquet(HMS_OLD)
    old["sensor_id"] = old["sensor_id"].astype(str)
    old["date"] = pd.to_datetime(old["date"]).dt.normalize()
    last_old = old["date"].max()
    scope = keys[keys["sensor_id"].isin(set(old["sensor_id"])) & (keys["date"] <= last_old)]
    a = scope.merge(old, on=["sensor_id", "date"], how="left").merge(
        hms.rename(columns={"hms_smoke": "new"}), on=["sensor_id", "date"], how="left").fillna(0)
    rep["smoke"]["vs_old_file"] = {
        "sensor_days_compared": int(len(a)), "old_file_last_day": str(last_old.date()),
        "old_file_sensors": int(old["sensor_id"].nunique()),
        "different": int((a["hms_smoke"] != a["new"]).sum())}
    oldq = pd.read_parquet(AQ_OLD)
    oldq["date"] = pd.to_datetime(oldq["date"]).dt.normalize()
    m = oldq.merge(aq, on=["cell_lat", "cell_lon", "date"], suffixes=("_old", "_new"))
    cmp_ = {"cell_days_compared": int(len(m)), "old_file_cells": int(len(oldq[["cell_lat", "cell_lon"]].drop_duplicates()))}
    for c in ("aod", "cams_pm25"):
        ok = m[c + "_old"].notna() & m[c + "_new"].notna()
        d = (m.loc[ok, c + "_new"] - m.loc[ok, c + "_old"])
        cmp_[c] = {"n": int(ok.sum()), "mean_abs_diff": float(d.abs().mean()),
                   "mean_diff": float(d.mean()), "max_abs_diff": float(d.abs().max()),
                   "corr": float(np.corrcoef(m.loc[ok, c + "_old"], m.loc[ok, c + "_new"])[0, 1]),
                   "old_mean": float(m.loc[ok, c + "_old"].mean())}
    rep["aerosol"]["vs_old_file"] = cmp_
    with open(REPORT, "w") as f:
        json.dump(rep, f, indent=2)
    print(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
