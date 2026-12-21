"""Descriptive measurements that the protocols and the docs lean on.

    sensor_correlation   how alike two sensors' daily PM2.5 is, by distance apart
    population_distance  how far Texans live from the nearest sensor
    weighted_curve       the distance curve averaged with those population shares
"""
from __future__ import annotations

import json
import os

import numpy as np
import pandas as pd

from . import config as C, metrics
from .data import haversine_km

CORR_BINS = [0, 2, 5, 10, 25, 50, 75, 100, 150, 200, 300, 500, 2000]
MIN_COMMON_DAYS = 100
TRACTS = os.path.join(C.ROOT, "backend", "static", "tract_lookup.parquet")


def pair_correlations(ds, sensors=None, min_days=MIN_COMMON_DAYS, max_pm=None):
    """Pearson r of same-day PM2.5 for every pair of the given sensors with at
    least min_days days in common. Returns (distance km, r, common days).
    max_pm: readings above it are left out (None: every reading is used)."""
    idx = np.where(ds.target_ok if sensors is None else sensors)[0]
    Y, M = ds.Y[:, idx], ds.M[:, idx]
    if max_pm is not None:
        M = np.where(Y > max_pm, 0.0, M)
        Y = Y * M
    Y2 = Y ** 2
    n = M.T @ M
    sx, sy = Y.T @ M, M.T @ Y
    sxy, sxx, syy = Y.T @ Y, Y2.T @ M, M.T @ Y2
    with np.errstate(all="ignore"):
        cov = sxy - sx * sy / n
        r = cov / np.sqrt((sxx - sx ** 2 / n) * (syy - sy ** 2 / n))
    iu = np.triu_indices(len(idx), 1)
    d, r, n = ds.DK[np.ix_(idx, idx)][iu], r[iu], n[iu]
    ok = (n >= min_days) & np.isfinite(r)
    return d[ok], r[ok], n[ok]


def sensor_correlation(ds, max_pm=None):
    d, r, n = pair_correlations(ds, max_pm=max_pm)
    rows = []
    for lo, hi in zip(CORR_BINS[:-1], CORR_BINS[1:]):
        m = (d >= lo) & (d < hi)
        if m.sum():
            rows.append({"km_from": lo, "km_to": hi, "pairs": int(m.sum()),
                         "median_r": float(np.median(r[m])), "p25_r": float(np.percentile(r[m], 25)),
                         "p75_r": float(np.percentile(r[m], 75)), "median_km": float(np.median(d[m]))})
    readings = ("all daily readings, including those above the training cap" if max_pm is None
                else "daily readings at or below %g ug/m3 only" % max_pm)
    return {"dataset": ds.name, "sensors": int(ds.target_ok.sum()), "pairs": int(len(d)),
            "min_common_days": MIN_COMMON_DAYS, "max_pm": max_pm,
            "note": "Texas sensors that pass screening; " + readings,
            "bins": rows}


def seed_robustness(docs, methods, names):
    """How much the distance curve depends on where the block boundaries fall.
    docs: {seed: results document}; the blocks come from k-means with that seed."""
    out = {"seeds": sorted(docs), "protocols": {}}
    for n in names:
        if not all(n in d["protocols"] for d in docs.values()):
            continue
        out["protocols"][n] = {}
        for m in methods:
            v = {s: d["protocols"][n]["methods"][m]["r2"] for s, d in docs.items()
                 if m in d["protocols"][n]["methods"]}
            if not v:
                continue
            a = np.array(list(v.values()), float)
            out["protocols"][n][m] = {"r2_by_seed": {str(k): float(x) for k, x in sorted(v.items())},
                                      "mean": float(a.mean()), "min": float(a.min()), "max": float(a.max()),
                                      "sd": float(a.std(ddof=1)) if len(a) > 1 else None}
        ms = out["protocols"][n]
        if "baseline:kriging" in ms:
            for m in methods:
                if m in ms and not m.startswith("baseline:"):
                    diff = [docs[s]["protocols"][n]["methods"][m]["r2"]
                            - docs[s]["protocols"][n]["methods"]["baseline:kriging"]["r2"] for s in sorted(docs)]
                    ms[m]["r2_minus_kriging_by_seed"] = [float(x) for x in diff]
                    ms[m]["seeds_where_model_beats_kriging"] = int(sum(x > 0 for x in diff))
    return out


def population_distance(ds, thresholds=(5, 10, 25, 50, 100, 150)):
    """Share of the Texas population (tract population at the tract's internal
    point) whose nearest screened sensor is within each distance."""
    t = pd.read_parquet(TRACTS)
    lat = t["lat"].to_numpy(float) if "lat" in t.columns else t["latitude"].to_numpy(float)
    lon = t["lon"].to_numpy(float) if "lon" in t.columns else t["longitude"].to_numpy(float)
    pop_col = "POPULATION" if "POPULATION" in t.columns else "population"
    pop = pd.to_numeric(t[pop_col], errors="coerce").fillna(0).to_numpy(float)
    pool = np.where(ds.pool_ok)[0]
    dmin = np.full(len(t), np.inf)
    for a in range(0, len(t), 500):
        D = haversine_km(lat[a:a + 500, None], lon[a:a + 500, None], ds.lat[pool][None, :], ds.lon[pool][None, :])
        dmin[a:a + 500] = D.min(1)
    tot = pop.sum()
    cum = {str(th): float(pop[dmin <= th].sum() / tot) for th in thresholds}
    edges = [0] + list(thresholds) + [np.inf]
    shares = [float(pop[(dmin >= lo) & (dmin < hi)].sum() / tot) for lo, hi in zip(edges[:-1], edges[1:])]
    return {"dataset": ds.name, "tracts": int(len(t)), "population": float(tot),
            "sensors_used": int(len(pool)), "share_within_km": cum,
            "bin_edges_km": [0] + list(thresholds) + ["inf"], "bin_shares": shares,
            "median_km": float(np.interp(0.5, np.cumsum(pop[np.argsort(dmin)]) / tot, np.sort(dmin))),
            "note": "tract population placed at the tract's internal point; nearest sensor of the "
                    "table's screened pool, inside or outside Texas"}


def weighted_curve(sums_by_buffer, shares, n_boot=C.N_BOOT, seed=0):
    """Population-weighted summary of the distance curve.

    sums_by_buffer  {buffer km: per-site sums} for one method, same sites in each
    shares          population share per distance bin, bins [0,5) [5,10) ... [150,inf)

    Two readings are reported because a buffer of b km means "nearest sensor at
    least b km away": 'conservative' scores every bin with the buffer at its
    FAR edge (a person 7 km from a sensor is scored as if 10 km away) and
    'optimistic' with the buffer at its NEAR edge. The truth lies between."""
    buffers = sorted(sums_by_buffer)
    near = buffers                           # [0, 5, 10, 25, 50, 100, 150]
    far = buffers[1:] + [buffers[-1]]        # [5, 10, 25, 50, 100, 150, 150]
    w = np.asarray(shares, float)
    present = np.all([sums_by_buffer[b]["n"] > 0 for b in buffers], axis=0)
    W = metrics.boot_weights(None, present, n_boot, seed)

    def combo(weights):
        per = {b: metrics.scores(sums_by_buffer[b], weights) for b in buffers}
        out = {}
        for tag, edge in (("optimistic", near), ("conservative", far)):
            o = {}
            for k in ("r2", "mae", "skill_vs_day", "site_rank_r"):
                o[k] = float(sum(wi * per[b][k] for wi, b in zip(w, edge)))
            o["rmse"] = float(np.sqrt(sum(wi * per[b]["rmse"] ** 2 for wi, b in zip(w, edge))))
            out[tag] = o
        return out
    point = combo(None)
    reps = [combo(W[i]) for i in range(n_boot)]
    for tag in point:
        point[tag]["ci95"] = {k: [float(np.nanpercentile([r[tag][k] for r in reps], 2.5)),
                                  float(np.nanpercentile([r[tag][k] for r in reps], 97.5))]
                              for k in list(point[tag])}
    point["shares"] = list(map(float, w))
    point["near_edge_buffers"], point["far_edge_buffers"] = near, far
    return point


def sensor_key(ids):
    """Sensor ids as text, the same whichever way a table holds them: the
    production loader turns them into text ("101808"), the repaired table
    keeps numbers (101808), and a float column would give 101808.0."""
    s = pd.Series(np.asarray(ids, dtype=object))
    n = pd.to_numeric(s, errors="coerce")
    whole = n.notna() & np.isfinite(n) & (n == np.floor(n))
    out = s.astype(str)
    out[whole] = n[whole].astype("int64").astype(str)
    return out.to_numpy()


def compare_tables(ds_a, pred_a, ds_b, pred_b, day_b=None, n_boot=C.N_BOOT, seed=0):
    """Two tables scored on the sensor-days they share. pred_* are per-row
    held-out predictions (NaN where not scored). Sites are the sensors; the
    bootstrap resamples the same sensors for both."""
    def rows(ds, pred):
        return pd.DataFrame({"sensor_id": sensor_key(ds.sensors["sensor_id"])[ds.si], "date": ds.date,
                             "y": ds.y, "p": pred})
    a, b = rows(ds_a, pred_a), rows(ds_b, pred_b)
    if day_b is not None:
        b["day"] = day_b
    m = a.merge(b, on=["sensor_id", "date"], suffixes=("_a", "_b"))
    m = m[np.isfinite(m["p_a"]) & np.isfinite(m["p_b"])]
    same_target = bool(np.allclose(m["y_a"], m["y_b"]))
    site, _ = pd.factorize(m["sensor_id"])
    day = m["day"].to_numpy(float) if "day" in m else None
    sa = metrics.site_sums(m["y_b"], m["p_a"], site, day, None)
    sb = metrics.site_sums(m["y_b"], m["p_b"], site, day, None)
    out = {"a": ds_a.name, "b": ds_b.name, "common_rows": int(len(m)), "common_sensors": int(site.max() + 1),
           "rows_only_in_a": int(np.isfinite(pred_a).sum() - len(m)), "rows_only_in_b": int(np.isfinite(pred_b).sum() - len(m)),
           "same_target_values": same_target,
           "scores_a": metrics.summarize(sa, n_boot, seed), "scores_b": metrics.summarize(sb, n_boot, seed),
           "b_minus_a": metrics.paired(sb, sa, n_boot, seed)}
    return out


def write_json(obj, name):
    os.makedirs(C.RESULTS, exist_ok=True)
    p = os.path.join(C.RESULTS, name)
    with open(p, "w") as f:
        json.dump(obj, f, indent=2)
    return p
