"""Score gridded PM2.5 products (CMAQ, a satellite product, a fused product)
against this repo's model and against kriging, ON IDENTICAL ROWS.

    python -m pipeline.validation.compare_grids --dataset v4 --model rf80 \\
        --grid cmaq=/data/ACONC_2025*.nc:PM25_TOT --grid satellite=/data/sat_pm25.nc \\
        --buffer 0 --out cmaq_vs_model

Two truths, kept apart:

    monitors   EPA reference monitors (the right truth for CMAQ and satellite
               products, which are on the mass scale). Our model and the
               PurpleAir interpolations are scored raw and after ONE straight
               line fitted on monitor-days before the test period.
    sensors    held-out PurpleAir sensor-days from a harness protocol (the
               truth the model was trained to). Gridded products are scored
               raw and after a line fitted on the SAME rows, which flatters
               them slightly and is labelled as such.

"Identical rows" means a row is scored only if every method has a value for
it: the days and places the gridded files do not cover are dropped for all.

Grids are read by pipeline/cmaq_adapter.py (UTC days by default, as everywhere
else in this repo). Nothing here has been run on real CMAQ output yet.
"""
from __future__ import annotations

import argparse
import json
import os

import numpy as np
import pandas as pd

from . import config as C, datasets, metrics, monitors, protocols, run


def _grid_at(g, lat, lon, days, r, q, **kw):
    """A grid's daily value for rows (day index r, point index q)."""
    s = g.sample_points(lat, lon, ids=np.arange(len(lat)), **kw)
    di = days.get_indexer(pd.DatetimeIndex(s["date"]))
    A = np.full((len(days), len(lat)), np.nan)
    ok = di >= 0
    A[di[ok], s["id"].to_numpy()[ok]] = s["value"].to_numpy(float)[ok]
    return A[r, q]


def at_monitors(ds, frame, grids, model="rf80", b=0.0, train_through=C.TRAIN_LAST_YEAR, test_from=None,
                n_boot=C.N_BOOT, seed=0, mon=None, with_kriging=True, **day_kw):
    """Every method at EPA monitors, scored on the monitor-days they all cover."""
    mon = mon or monitors.Monitors(ds, frame)
    test_from = C.TRAIN_LAST_YEAR + 1 if test_from is None else test_from
    est, mass_scale = {}, set()
    p, nb, _ = monitors.predict(ds, mon, model, b, train_through)
    est["model:" + model] = p
    for k, v in mon.references(ds, b, nb, with_kriging).items():
        if k in ("kriging", "idw", "nbr50", "epa_idw"):
            est[k] = v
    mass_scale.add("epa_idw")
    for name, g in grids.items():
        est["grid:" + name] = _grid_at(g, mon.lat, mon.lon, ds.days, mon.r, mon.q, **day_kw)
        mass_scale.add("grid:" + name)
    common = np.all([np.isfinite(v) for v in est.values()], axis=0)
    rows = common & mon.tx[mon.q] & (mon.year >= test_from)
    out = {"truth": "EPA monitors (Texas)", "buffer_km": b, "test_from_year": test_from,
           "identical_rows": int(rows.sum()), "monitor_sites": int(len(np.unique(mon.q[rows]))),
           "first_day": str(mon.date[rows].min().date()) if rows.any() else None,
           "last_day": str(mon.date[rows].max().date()) if rows.any() else None,
           "rows_dropped_because_a_grid_has_no_value": int((mon.tx[mon.q] & (mon.year >= test_from)).sum() - rows.sum()),
           "methods": {}, "paired_vs": "model:" + model, "paired": {}}
    if rows.sum() < 30:
        out["note"] = "fewer than 30 identical rows: nothing scored"
        return out
    sums = {}
    for name, e in est.items():
        s, line = monitors.site_stats(mon, e, test_from, rescale=name not in mass_scale, rows=rows)
        sums[name] = s
        out["methods"][name] = {k: metrics.summarize(v, n_boot, seed) for k, v in s.items()}
        out["methods"][name]["scale"] = "mass (no rescale)" if name in mass_scale else "PurpleAir (raw and rescaled)"
        if line:
            out["methods"][name]["line"] = line
    ref = sums["model:" + model]
    for name, s in sums.items():
        if name != "model:" + model:
            out["paired"][name] = {kind: metrics.paired(s.get(kind, s["raw"]), ref[kind], n_boot, seed) for kind in ref}
    return out


def at_sensors(ds, grids, proto="block_b25", model="rf80", n_boot=C.N_BOOT, seed=0, **day_kw):
    """Every method at held-out PurpleAir sensors of one harness protocol,
    scored on the sensor-days they all cover. Needs the protocol to have been
    run already (python -m pipeline.validation.cli run ...)."""
    est = {"model:" + model: run.load_pred(ds, proto, model, seed)}
    for b in ("kriging", "idw", "nbr50"):
        est[b] = run.load_pred(ds, proto, "baseline:" + b, seed)
    day = run.load_pred(ds, proto, "baseline:day_mean", seed)
    missing = [k for k, v in est.items() if v is None]
    if missing:
        raise RuntimeError("run protocol %s for %s first (no cached predictions for %s)" % (proto, ds.name, missing))
    for name, g in grids.items():
        est["grid:" + name] = _grid_at(g, ds.lat, ds.lon, ds.days, ds.di, ds.si, **day_kw)
    rows = np.all([np.isfinite(v) for v in est.values()], axis=0)
    out = {"truth": "held-out PurpleAir sensor-days", "protocol": proto, "identical_rows": int(rows.sum()),
           "sensors": int(len(np.unique(ds.si[rows]))), "methods": {}, "paired_vs": "model:" + model, "paired": {}}
    if rows.sum() < 30:
        out["note"] = "fewer than 30 identical rows: nothing scored"
        return out
    y, si = ds.y[rows], ds.si[rows]
    d = day[rows] if day is not None else None
    sums = {}
    for name, e in est.items():
        s = {"raw": metrics.site_sums(y, e[rows], si, d, ds.S)}
        entry = {"raw": metrics.summarize(s["raw"], n_boot, seed)}
        if name.startswith("grid:"):
            A = np.c_[np.ones(rows.sum()), e[rows]]
            coef, *_ = np.linalg.lstsq(A, y, rcond=None)
            s["rescaled_in_sample"] = metrics.site_sums(y, np.maximum(0.0, A @ coef), si, d, ds.S)
            entry["rescaled_in_sample"] = metrics.summarize(s["rescaled_in_sample"], n_boot, seed)
            entry["line"] = {"intercept": float(coef[0]), "slope": float(coef[1]),
                             "note": "fitted on the scored rows themselves: optimistic for this product"}
        sums[name] = s
        out["methods"][name] = entry
    ref = sums["model:" + model]["raw"]
    for name, s in sums.items():
        if name != "model:" + model:
            out["paired"][name] = {k: metrics.paired(v, ref, n_boot, seed) for k, v in s.items()}
    return out


def _parse_grid(spec):
    from pipeline.cmaq_adapter import GridSeries
    name, rest = spec.split("=", 1)
    path, _, var = rest.partition(":")
    return name, GridSeries(path, var=var or None)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dataset", default="v4", choices=datasets.NAMES)
    ap.add_argument("--model", default="rf80")
    ap.add_argument("--grid", action="append", required=True, metavar="NAME=PATH_OR_GLOB[:VARIABLE]")
    ap.add_argument("--buffer", type=float, default=0.0)
    ap.add_argument("--protocol", default="block_b25", help="harness protocol for the sensor truth")
    ap.add_argument("--day", choices=["utc", "local"], default="utc")
    ap.add_argument("--utc-offset-hours", type=float, default=-6.0)
    ap.add_argument("--min-hours", type=int, default=18)
    ap.add_argument("--test-from", type=int)
    ap.add_argument("--n-boot", type=int, default=C.N_BOOT)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    ds, frame = datasets.get_with_frame(a.dataset)
    grids = dict(_parse_grid(g) for g in a.grid)
    kw = dict(day=a.day, utc_offset_hours=a.utc_offset_hours, min_hours=a.min_hours)
    doc = {"written_by": "python -m pipeline.validation.compare_grids", "dataset": ds.describe(),
           "grids": {k: g.report(**kw) for k, g in grids.items()},
           "at_monitors": at_monitors(ds, frame, grids, a.model, a.buffer, test_from=a.test_from, n_boot=a.n_boot, **kw)}
    try:
        doc["at_sensors"] = at_sensors(ds, grids, a.protocol, a.model, a.n_boot, **kw)
    except RuntimeError as e:
        doc["at_sensors"] = {"skipped": str(e)}
    os.makedirs(C.RESULTS, exist_ok=True)
    path = os.path.join(C.RESULTS, a.out if a.out.endswith(".json") else a.out + ".json")
    with open(path, "w") as f:
        json.dump(doc, f, indent=1)
    for block in ("at_monitors", "at_sensors"):
        b = doc[block]
        if "methods" not in b:
            print(block, b.get("skipped") or b.get("note"))
            continue
        print("\n%s: %d identical rows" % (b["truth"], b["identical_rows"]))
        for name, m in b["methods"].items():
            for kind in [k for k in m if isinstance(m[k], dict) and "r2" in m[k]]:
                s = m[kind]
                print("  %-18s %-20s R2 %6.3f  MAE %6.3f  bias %+6.3f  site rank r %6.3f" % (
                    name, kind, s["r2"], s["mae"], s["bias"], s["site_rank_r"]))
    print("\nwrote", os.path.relpath(path, C.ROOT))


if __name__ == "__main__":
    main()
