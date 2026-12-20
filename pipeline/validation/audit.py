"""Leak checks the harness runs on every fold before it trusts a score.

1. Structural check (exact). Scramble the held-out readings and rebuild the
   model inputs. Nothing a model is trained on may move, and a held-out row's
   own inputs may not move when its own sensor (and every sensor inside the
   buffer) is scrambled. If an input does move, a held-out reading is reaching
   the model through it.

2. Tripwire (statistical). No single input column may track the held-out
   target almost perfectly. This catches a leak that was computed outside the
   harness and arrives as a ready-made column.

The random-row split fails check 1 by design (a training row's neighbour mean
contains held-out readings); it is reported with that label and never used as
an accuracy claim. Any other protocol that fails raises LeakError.

What these checks do NOT cover: a nearby sensor that reads almost the same as
the held-out one is not a leak in this sense, it is real information that a
place without a sensor would not have. That is what the distance buffers are for.
"""
from __future__ import annotations

from contextlib import contextmanager

import numpy as np

from .features import assemble
from .protocols import fold_rows

TRIPWIRE_R = 0.97
SHIFT = 1000.0


class LeakError(RuntimeError):
    pass


@contextmanager
def scrambled(ds, cells):
    """Temporarily replace the readings at boolean T x S `cells` with nonsense."""
    hit = cells & (ds.M > 0)
    keep = ds.Y[hit].copy()
    rng = np.random.RandomState(0)
    ds.Y[hit] = keep[rng.permutation(len(keep))] + SHIFT
    ds.Y2 = ds.Y ** 2
    try:
        yield
    finally:
        ds.Y[hit] = keep
        ds.Y2 = ds.Y ** 2


def _same(a, b):
    return np.allclose(a, b, rtol=0, atol=1e-6, equal_nan=True)


def structural(ds, fold, n_probe=4, seed=0, build=assemble):
    """Returns {"train_ok", "test_ok", ...}; see the module docstring."""
    tr, te = fold_rows(ds, fold)
    out = {"train_ok": True, "test_ok": True, "probed_sensors": 0}
    if not len(tr) or not len(te):
        return out
    # the held-out cells: every (day, sensor) that is scored in this fold
    held = np.zeros((ds.T, ds.S), bool)
    held[ds.di[te], ds.si[te]] = True
    Xtr, nb_tr = build(ds, tr, fold.train_pool, fold.b)
    grand = nb_tr["grand"]
    with scrambled(ds, held):
        Xtr2, _ = build(ds, tr, fold.train_pool, fold.b)
    out["train_ok"] = bool(_same(Xtr, Xtr2))
    if not out["train_ok"]:
        moved = ~np.isclose(Xtr, Xtr2, rtol=0, atol=1e-6, equal_nan=True)
        out["train_columns_moved"] = [ds.features[j] for j in np.where(moved.any(0))[0]]
        out["train_rows_moved"] = int(moved.any(1).sum())
    sensors = np.unique(ds.si[te])
    rng = np.random.RandomState(seed)
    for s in rng.choice(sensors, size=min(n_probe, len(sensors)), replace=False):
        rows = te[ds.si[te] == s]
        X1, _ = build(ds, rows, fold.test_pool, fold.b, grand)
        cells = np.zeros((ds.T, ds.S), bool)
        cells[:, s] = True
        if fold.b > 0:
            cells[:, (ds.DK[s] >= 0) & (ds.DK[s] <= fold.b)] = True
        with scrambled(ds, cells):
            X2, _ = build(ds, rows, fold.test_pool, fold.b, grand)
        out["probed_sensors"] += 1
        if not _same(X1, X2):
            moved = ~np.isclose(X1, X2, rtol=0, atol=1e-6, equal_nan=True)
            out["test_ok"] = False
            out["test_columns_moved"] = [ds.features[j] for j in np.where(moved.any(0))[0]]
            break
    return out


def tripwire(ds, X, y, threshold=TRIPWIRE_R):
    """Input columns whose correlation with the held-out target is implausibly high."""
    hits = []
    y = np.asarray(y, float)
    if len(y) < 50 or y.std() == 0:
        return hits
    for j, f in enumerate(ds.features):
        x = X[:, j].astype(float)
        ok = np.isfinite(x)
        if ok.sum() < 50 or x[ok].std() == 0:
            continue
        r = float(np.corrcoef(x[ok], y[ok])[0, 1])
        if abs(r) >= threshold:
            hits.append({"feature": f, "r": r})
    return hits


def baselines_structural(ds, fold, n_probe=3, seed=0, monitors=None):
    """The reference methods must obey the same rule as the model inputs: a
    held-out sensor's estimate may not move when that sensor, and every sensor
    inside the buffer, is scrambled. Returns the names that moved."""
    from . import baselines
    tr, te = fold_rows(ds, fold)
    moved = set()
    if not len(tr) or not len(te):
        return []
    params = baselines.fit_variogram(ds, fold.train_sensors, np.unique(ds.di[tr]))
    sensors = np.unique(ds.si[te])
    rng = np.random.RandomState(seed)

    def estimates(rows):
        out = {"nearest": baselines.nearest(ds, rows, fold.test_pool, fold.b)[0],
               "idw": baselines.idw(ds, rows, fold.test_pool, fold.b)[0],
               "kriging": baselines.kriging(ds, rows, fold.test_pool, fold.b, params)[0]}
        return out
    for s in rng.choice(sensors, size=min(n_probe, len(sensors)), replace=False):
        rows = te[ds.si[te] == s]
        a = estimates(rows)
        cells = np.zeros((ds.T, ds.S), bool)
        cells[:, s] = True
        if fold.b > 0:
            cells[:, (ds.DK[s] >= 0) & (ds.DK[s] <= fold.b)] = True
        with scrambled(ds, cells):
            b = estimates(rows)
        moved |= {k for k in a if not _same(a[k], b[k])}
    return sorted(moved)
