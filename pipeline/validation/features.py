"""Fold-dependent model inputs: the same-day neighbour features and the
distance to the nearest sensor, rebuilt for every fold from an explicit pool
of sensors and an explicit buffer.

    pool   which sensors may be used as neighbours at all
    b      buffer in km: sensors within b km of the row's own sensor are
           ignored, as if they did not exist

A candidate input, idw_pm25, is built here too when a feature list asks for
it: the inverse-distance-squared average of every usable sensor within
baselines.IDW_MAX_KM (the reference method "idw", handed to the model as an
input). It obeys the same pool and buffer as the neighbour means.

A row's own sensor is never its own neighbour (the distance matrix carries -1
on the diagonal). The fallbacks are the production ones
(pipeline/neighbor_features.py): with no sensor inside 50 km the 50 km mean
becomes the same-day mean of every usable sensor, then the pool's overall
mean; the 25 and 100 km means fall back to that filled 50 km value; counts and
the 50 km standard deviation stay 0.
"""
from __future__ import annotations

import numpy as np

from . import config as C


def usable(ds, pool, b):
    """S x S boolean: column sensor j may serve row sensor i."""
    ok = (ds.DK > b) if b > 0 else (ds.DK >= 0)
    return ok & pool[None, :]


def usable_at(D, pool, b):
    """U x S boolean for arbitrary points (D holds point-to-sensor km): sensor
    j may serve point i. A point that is not a sensor has no self to exclude."""
    return ((D > b) if b > 0 else (D >= 0)) & pool[None, :]


IDW_FEATURE = "idw_pm25"


def block_at(pv, D, ok, r, pos, pool, grand=None, with_idw=False):
    """The neighbour features at arbitrary points.

    pv    anything with Y, Y2, M (T x S): the readings that may be used
    D,ok  U x S distances and the usable mask for the U distinct points
    r,pos day index and point index of every row
    with_idw  also return idw_pm25 (see the module docstring)
    """
    mu, ct = {}, {}
    with np.errstate(all="ignore"):
        for R in C.RADII_KM:
            W = (ok & (D <= R)).astype(float)
            ct[R] = (pv.M @ W.T)[r, pos]
            mu[R] = (pv.Y @ W.T)[r, pos] / ct[R]
            if R == 50:
                sd = np.sqrt(np.maximum((pv.Y2 @ W.T)[r, pos] / ct[R] - mu[R] ** 2, 0.0))
        W = ok.astype(float)
        c = (pv.M @ W.T)[r, pos]
        day = (pv.Y @ W.T)[r, pos] / c
    if grand is None:
        dd = np.unique(r)
        grand = pv.Y[np.ix_(dd, pool)].sum() / max(pv.M[np.ix_(dd, pool)].sum(), 1.0)
    day = np.where(c > 0, day, grand)
    m50 = np.where(ct[50] > 0, mu[50], day)
    m25 = np.where(ct[25] > 0, mu[25], m50)
    m100 = np.where(ct[100] > 0, mu[100], m50)
    dn = np.where(ok, D, np.inf).min(1)[pos]
    dn[~np.isfinite(dn)] = 999.0
    out = {"nbr_pm25_25km": m25, "nbr_count_25km": ct[25], "nbr_pm25_50km": m50,
           "nbr_count_50km": ct[50], "nbr_std_50km": np.where(ct[50] > 1, sd, 0.0),
           "nbr_pm25_100km": m100, "nbr_count_100km": ct[100],
           "dist_to_nearest_sensor": dn, "day_mean": day, "grand": float(grand),
           "n_rows_on_last_resort_fill": int((c <= 0).sum())}
    if with_idw:
        from . import baselines        # imported here: baselines imports this module
        est, has = baselines.idw_at(pv, D, ok, r, pos)
        out[IDW_FEATURE] = np.where(has, est, day)      # no sensor in range: the same-day mean, as the reference method does
    return out


def neighbor_block(ds, rows, pool, b, grand=None):
    """Neighbour features and two plain baselines for the given target rows.

    grand is the last-resort fill (used only on a day when no usable sensor
    reported at all). Left as None it is the pool's mean over the days of
    `rows`; a fold passes the value from its TRAINING rows when it builds its
    test rows, so that fill never contains a held-out reading."""
    ok = usable(ds, pool, b)
    r, s = ds.di[rows], ds.si[rows]
    us = np.unique(s)                       # only these sensors' columns are needed
    pos = np.searchsorted(us, s)
    return block_at(ds, ds.DK[us], ok[us], r, pos, pool, grand, with_idw=IDW_FEATURE in ds.features)


def assemble(ds, rows, pool, b, grand=None):
    """Model input matrix for rows, plus the neighbour block it was built from."""
    nb = neighbor_block(ds, rows, pool, b, grand)
    X = ds.X0[rows].copy()
    for j, f in enumerate(ds.features):
        if f in nb and f not in ("grand", "day_mean"):
            X[:, j] = nb[f]
    return X, nb


def fit_fill(ds, Xtr):
    """Per-feature fill values from the TRAINING rows of a fold only."""
    with np.errstate(all="ignore"):
        med = np.nanmedian(Xtr, axis=0)
    med = np.where(np.isfinite(med), med, 0.0)
    for j, f in enumerate(ds.features):
        if f in ds.keep_missing:
            med[j] = np.nan
    return med


def apply_fill(X, med):
    bad = ~np.isfinite(X)
    if bad.any():
        X = X.copy()
        X[bad] = np.broadcast_to(med, X.shape)[bad]
    return X
