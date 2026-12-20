"""D8: is the calibrated map's edge over "interpolate the EPA monitors and
ignore the model" real, or is it the baseline being tuned on a coarse grid?

    python -m pipeline.validation.monitor_baseline_tuning <backtest dir>

<backtest dir> is a finished run of pipeline/calibration_backtest (its README
says how to build one): monitor_days.parquet and results/shipped_preds.parquet.

The published backtest tunes the monitors-only baseline (MO: the median of the
other monitors plus a Gaussian-kernel correction) over length scales of 25, 50,
100, 200, 300 and 400 km. Nothing lies between 100 and 200. This script scores
the same baseline, with the backtest's own code and folds, on a finer grid,
picks the setting on the tuning period (2023 and 2024) exactly as the backtest
does (lowest sum of the two protocols' MAE), and then asks on the test period
(2025 on, Texas monitors) how far the shipped calibration is ahead of it.

    P1   each monitor held out in turn, every other monitor available
    P2   the held-out monitor and every monitor within 50 km of it removed

Intervals resample whole days and, separately, whole monitors. The second is
the honest one for a claim about places.

Writes docs/validation/results/monitor_baseline_tuning.json.
"""
from __future__ import annotations

import importlib.util
import os
import sys

import numpy as np
import pandas as pd

from . import analysis, config as C, provenance

SCRIPTS = os.path.join(C.PIPE, "calibration_backtest", "scripts")
PUBLISHED_L = (25.0, 50.0, 100.0, 200.0, 300.0, 400.0)
FINE_L = (25.0, 50.0, 75.0, 100.0, 125.0, 150.0, 175.0, 200.0, 250.0, 300.0, 400.0)
PUBLISHED_K = (0.1, 0.5, 1.0, 2.0)
FINE_K = (0.01, 0.02, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0)
N_BOOT = 2000


def _load(name):
    if SCRIPTS not in sys.path:
        sys.path.insert(0, SCRIPTS)
    spec = importlib.util.spec_from_file_location(name, os.path.join(SCRIPTS, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def tag(L, k):
    return "MO_L%g_k%g" % (L, k)


def monitors_only(D, F, y, E, lengths, ks):
    """The backtest's MO for every (L, k): {tag: prediction at each held-out monitor}."""
    n = len(y)
    g = E.mmed(np.broadcast_to(y, (n, n)), F)
    R = y[None, :] - g[:, None]
    out = {}
    for L in lengths:
        Kw = np.exp(-(D / L) ** 2)
        for k in ks:
            v = g + E.kcorr(Kw, F, R, k)
            out[tag(L, k)] = np.maximum(np.where(np.isfinite(v), v, np.nan), 0.0)
    return out


def predictions(bt, E, B, lengths=FINE_L, ks=FINE_K):
    d = B.load(os.path.join(bt, "monitor_days.parquet"), "model")
    rows = []
    for day, g in d.groupby("date", sort=True):
        y = g["truth"].to_numpy(float)
        lat, lon = g["lat"].to_numpy(float), g["lon"].to_numpy(float)
        D = B.hav(lat[:, None], lon[:, None], lat[None, :], lon[None, :])
        for proto in ("P1", "P2"):
            F = B.fold_mask(D, proto)
            base = g[["site_id", "date", "truth", "is_tx", "period"]].copy()
            base["protocol"] = proto
            base["scored"] = F.sum(1) >= B.MIN_TRAIN
            pdf = pd.DataFrame(monitors_only(D, F, y, E, lengths, ks), index=base.index)
            rows.append(pd.concat([base, pdf], axis=1))
    return pd.concat(rows, ignore_index=True)


def boot(e, by, n_boot=N_BOOT, seed=0):
    """Interval for mean(a) - mean(b), resampling whole groups (days or monitors)."""
    g = e.groupby(by).agg(n=("a", "size"), a=("a", "sum"), b=("b", "sum"))
    n, a, b = g["n"].to_numpy(float), g["a"].to_numpy(), g["b"].to_numpy()
    idx = np.random.default_rng(seed).integers(0, len(g), size=(n_boot, len(g)))
    diff = (a[idx].sum(1) - b[idx].sum(1)) / n[idx].sum(1)
    return [float(x) for x in np.percentile(diff, [2.5, 97.5])]


def choose(mae_train, lengths, ks):
    """The backtest's rule: lowest P1 + P2 MAE on the tuning period."""
    cands = [tag(L, k) for L in lengths for k in ks]
    return min(cands, key=lambda c: mae_train["P1"][c] + mae_train["P2"][c])


def build(bt, n_boot=N_BOOT):
    E, B = _load("evaluate"), _load("bt_common")
    res = predictions(bt, E, B)
    cols = [c for c in res.columns if c.startswith("MO_L")]
    ship = pd.read_parquet(os.path.join(bt, "results", "shipped_preds.parquet"),
                           columns=["site_id", "date", "protocol", "SHIPPED", "scored"])
    ship["date"] = pd.to_datetime(ship["date"]).dt.normalize()
    j = res.merge(ship.rename(columns={"scored": "scored_shipped"}), on=["site_id", "date", "protocol"], validate="1:1")
    j = j[j["scored"] & j["scored_shipped"] & j["is_tx"]]
    mae = {per: {p: {c: float((s[c] - s["truth"]).abs().mean()) for c in cols}
                 for p, s in j[j["period"] == per].groupby("protocol")} for per in ("train", "test")}
    out = {"written_by": "python -m pipeline.validation.monitor_baseline_tuning", **provenance.stamp(),
           "tuning_period": "through %s" % B.TRAIN_END.date(), "test_period": "from %s" % B.TEST_START.date(),
           "rule": "lowest P1 + P2 MAE on the tuning period, Texas monitors, scored folds",
           "grids": {"published": {"length_km": list(PUBLISHED_L), "k": list(PUBLISHED_K)},
                     "fine": {"length_km": list(FINE_L), "k": list(FINE_K)}},
           "by_length_km": {}, "choices": {}}
    for L in FINE_L:
        best_k = min(FINE_K, key=lambda k: mae["train"]["P1"][tag(L, k)] + mae["train"]["P2"][tag(L, k)])
        c = tag(L, best_k)
        out["by_length_km"]["%g" % L] = {"k_chosen_on_tuning_period": best_k,
                                          "train_mae": {p: mae["train"][p][c] for p in ("P1", "P2")},
                                          "test_mae": {p: mae["test"][p][c] for p in ("P1", "P2")}}
    test = j[j["period"] == "test"]
    for name, (Ls, ks) in {"published_grid": (PUBLISHED_L, PUBLISHED_K), "fine_grid": (FINE_L, FINE_K)}.items():
        c = choose(mae["train"], Ls, ks)
        blk = {"chosen": c, "protocols": {}}
        for p in ("P1", "P2"):
            s = test[test["protocol"] == p]
            e = pd.DataFrame({"date": s["date"].to_numpy(), "site": s["site_id"].to_numpy(),
                              "a": (s["SHIPPED"] - s["truth"]).abs().to_numpy(),
                              "b": (s[c] - s["truth"]).abs().to_numpy()})
            per_site = e.groupby("site")[["a", "b"]].mean()
            lo, hi = boot(e, "site", n_boot)
            blk["protocols"][p] = {
                "monitor_days": int(len(s)), "monitors": int(e["site"].nunique()),
                "shipped_mae": float(e["a"].mean()), "monitors_only_mae": float(e["b"].mean()),
                "shipped_minus_monitors_only": float(e["a"].mean() - e["b"].mean()),
                "ci95_resampling_days": boot(e, "date", n_boot),
                "ci95_resampling_monitors": [lo, hi],
                "distinguishable_resampling_monitors": bool(hi < 0 or lo > 0),
                "monitors_where_shipped_is_better": int((per_site["a"] < per_site["b"]).sum())}
        out["choices"][name] = blk
    return out


def main(argv=None):
    bt = (argv or sys.argv[1:])[0]
    out = build(bt)
    path = analysis.write_json(out, "monitor_baseline_tuning.json")
    for name, blk in out["choices"].items():
        for p, r in blk["protocols"].items():
            print("  %-15s %-14s %s  shipped %.3f  monitors only %.3f  diff %+.3f  days [%+.3f, %+.3f]  monitors [%+.3f, %+.3f]"
                  % (name, blk["chosen"], p, r["shipped_mae"], r["monitors_only_mae"], r["shipped_minus_monitors_only"],
                     *r["ci95_resampling_days"], *r["ci95_resampling_monitors"]))
    print("wrote", os.path.relpath(path, C.ROOT))


if __name__ == "__main__":
    sys.exit(main())
