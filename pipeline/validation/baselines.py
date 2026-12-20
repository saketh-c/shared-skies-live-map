"""Reference methods that every model is printed next to. All of them see
exactly what the model sees: the same pool of sensors and the same buffer.

    day_mean       same-day average of every usable sensor ("what kind of day is it")
    nearest        the nearest usable sensor that reported that day
    nbr50          same-day average within 50 km (the model's own main input)
    idw            inverse-distance-squared average of usable sensors within IDW_MAX_KM
    kriging        ordinary kriging from the K_NEAREST nearest usable sensors, with
                   one exponential variogram fitted to the TRAINING sensors of the fold
    epa_idw        inverse-distance-squared average of EPA monitors only (no PurpleAir)
    epa_idw_fit    the same, put on the PurpleAir scale with a line fitted on the
                   training sensors of the fold (the two networks read on different scales)
"""
from __future__ import annotations

import numpy as np
from scipy.optimize import curve_fit

from .features import usable

IDW_MAX_KM = 250.0
IDW_MIN_KM = 0.1
K_NEAREST = 16
VARIOGRAM_BINS = np.array([0, 2, 5, 10, 15, 25, 40, 60, 80, 100, 150, 200, 300, 400], float)


def describe(name) -> str:
    """The settings of a reference method as text (part of the prediction cache key)."""
    return {"idw": "idw power=2 max_km=%g min_km=%g" % (IDW_MAX_KM, IDW_MIN_KM),
            "kriging": "ordinary kriging k=%d exponential variogram (training sensors, training days) bins=%s min_pair_days=30 candidates=150"
                       % (K_NEAREST, VARIOGRAM_BINS.tolist()),
            "epa_idw": "epa idw power=2 max_km=%g min_km=%g" % (IDW_MAX_KM, IDW_MIN_KM),
            "epa_idw_fit": "epa idw power=2 max_km=%g min_km=%g + line fitted on training sensors (>100 rows)"
                           % (IDW_MAX_KM, IDW_MIN_KM)}.get(name, name)


def _points(ds, rows, pool, b):
    """(D, ok, r, pos) for sensor rows, in the form the *_at functions take."""
    ok = usable(ds, pool, b)
    r, s = ds.di[rows], ds.si[rows]
    us = np.unique(s)
    return ds.DK[us], ok[us], r, np.searchsorted(us, s)


def idw_at(pv, D, ok, r, pos, power=2.0):
    """pv: anything with Y, M (T x S). D, ok: U x S for the U distinct points."""
    d = np.maximum(D, IDW_MIN_KM)
    W = np.where(ok & (D <= IDW_MAX_KM), d ** -power, 0.0)
    with np.errstate(all="ignore"):
        den = (pv.M @ W.T)[r, pos]
        est = (pv.Y @ W.T)[r, pos] / den
    return est, den > 0


def idw(ds, rows, pool, b, power=2.0):
    return idw_at(ds, *_points(ds, rows, pool, b), power=power)


def nearest_at(pv, D, ok, r, pos):
    est = np.full(len(r), np.nan)
    for u in np.unique(pos):
        m = pos == u
        cand = np.where(ok[u])[0]
        if not len(cand):
            continue
        cand = cand[np.argsort(D[u, cand])]
        Mc = pv.M[np.ix_(r[m], cand)] > 0
        first = Mc.argmax(1)
        has = Mc.any(1)
        v = pv.Y[r[m], cand[first]]
        est[np.where(m)[0][has]] = v[has]
    return est, np.isfinite(est)


def nearest(ds, rows, pool, b):
    return nearest_at(ds, *_points(ds, rows, pool, b))


# ── ordinary kriging ─────────────────────────────────────────────────────────
def _expo(h, nugget, psill, rng):
    return nugget + psill * (1.0 - np.exp(-h / rng))


def fit_variogram(ds, sensors, days=None):
    """Exponential variogram of same-day PM2.5 differences between pairs of
    the given sensors (pooled over days). Returns (nugget, partial sill, range km).
    days: indices of the days that may be used (None: all). A fold that holds
    out a period passes its training days, so the variogram never sees the
    held-out period."""
    idx = np.where(sensors)[0]
    Y, M, Y2 = ds.Y[:, idx], ds.M[:, idx], ds.Y2[:, idx]
    if days is not None:
        Y, M, Y2 = Y[days], M[days], Y2[days]
    n = M.T @ M                                   # days both reported
    ss = Y2.T @ M + M.T @ Y2 - 2.0 * (Y.T @ Y)    # sum of squared differences
    D = ds.DK[np.ix_(idx, idx)]
    iu = np.triu_indices(len(idx), 1)
    d, n, ss = D[iu], n[iu], ss[iu]
    keep = n >= 30
    d, n, ss = d[keep], n[keep], ss[keep]
    h, g, w = [], [], []
    for lo, hi in zip(VARIOGRAM_BINS[:-1], VARIOGRAM_BINS[1:]):
        m = (d >= lo) & (d < hi)
        if n[m].sum() > 0:
            h.append(np.average(d[m], weights=n[m]))
            g.append(0.5 * ss[m].sum() / n[m].sum())
            w.append(n[m].sum())
    h, g, w = np.array(h), np.array(g), np.array(w, float)
    if len(h) < 4:
        return 1.0, float(np.nanmax(g)) if len(g) else 10.0, 100.0
    p0 = [max(g[0] * 0.8, 0.1), max(g[-1] - g[0], 0.5), 100.0]
    try:
        p, _ = curve_fit(_expo, h, g, p0=p0, sigma=1.0 / np.sqrt(w), maxfev=20000,
                         bounds=([0.0, 1e-6, 5.0], [np.inf, np.inf, 5000.0]))
    except Exception:
        p = p0
    return float(p[0]), float(p[1]), float(p[2])


def ok_weights(Dnn, d0, nugget, psill, rng, valid):
    """Ordinary-kriging weights for a batch. Dnn: B x k x k distances among the
    neighbours, d0: B x k distances to the target, valid: B x k. Invalid slots
    get weight 0."""
    B, k = d0.shape
    sill = nugget + psill
    Cnn = psill * np.exp(-Dnn / rng)
    eye = np.eye(k, dtype=bool)[None]
    Cnn = np.where(eye, sill, Cnn)
    bad = ~valid
    # an invalid slot is cut out: no covariance with anything, huge variance
    Cnn = np.where(bad[:, :, None] | bad[:, None, :], 0.0, Cnn)
    Cnn = np.where(eye & bad[:, :, None], 1e9 * sill, Cnn)
    c0 = np.where(valid, psill * np.exp(-d0 / rng), 0.0)
    A = np.zeros((B, k + 1, k + 1))
    A[:, :k, :k] = Cnn
    A[:, :k, k] = np.where(valid, 1.0, 0.0)
    A[:, k, :k] = np.where(valid, 1.0, 0.0)
    A[:, k, k] = np.where(valid.any(1), 0.0, 1.0)     # keeps an empty row solvable
    rhs = np.zeros((B, k + 1))
    rhs[:, :k] = c0
    rhs[:, k] = 1.0
    sol = np.linalg.solve(A, rhs[:, :, None])[:, :k, 0]
    return np.where(valid, sol, 0.0)


def kriging_at(pv, D, ok, r, pos, params, k=K_NEAREST, batch=20000):
    """Ordinary kriging at arbitrary points. pv needs Y, M and the sensor-to-
    sensor distances DK."""
    nugget, psill, rng = params
    nugget = max(nugget, 1e-3 * psill)          # co-located sensors must not make the system singular
    est = np.full(len(r), np.nan)
    for u in np.unique(pos):
        m = np.where(pos == u)[0]
        cand = np.where(ok[u])[0]
        if not len(cand):
            continue
        cand = cand[np.argsort(D[u, cand])][:150]
        Mc = pv.M[np.ix_(r[m], cand)] > 0                       # days x candidates
        order = np.argsort(~Mc, axis=1, kind="stable")[:, :k]   # first k that reported
        valid = np.take_along_axis(Mc, order, 1)
        nb = cand[order]                                        # days x kk sensor indices
        vals = pv.Y[r[m][:, None], nb]
        d0 = D[u][nb]
        for a in range(0, len(m), batch):
            sl = slice(a, a + batch)
            Dnn = np.maximum(pv.DK[nb[sl][:, :, None], nb[sl][:, None, :]], 0.0)
            w = ok_weights(Dnn, d0[sl], nugget, psill, rng, valid[sl])
            tot = w.sum(1)
            with np.errstate(all="ignore"):
                e = (w * np.where(valid[sl], vals[sl], 0.0)).sum(1) / tot
            e[~valid[sl].any(1)] = np.nan
            est[m[sl]] = e
    return est, np.isfinite(est)


def kriging(ds, rows, pool, b, params, k=K_NEAREST, batch=20000):
    return kriging_at(ds, *_points(ds, rows, pool, b), params, k=k, batch=batch)


# ── EPA monitors only ────────────────────────────────────────────────────────
class MonitorField:
    """Daily EPA monitor values as a day x monitor matrix aligned to ds.days."""

    def __init__(self, ds, truth):
        import pandas as pd
        t = truth.copy()
        t["date"] = pd.to_datetime(t["date"]).dt.normalize()
        t = t[t["date"].isin(ds.days)]
        sites = t.drop_duplicates("site_id").reset_index(drop=True)
        code = {sid: i for i, sid in enumerate(sites["site_id"])}
        di = ds.days.get_indexer(t["date"])
        mi = t["site_id"].map(code).to_numpy()
        self.V = np.zeros((ds.T, len(sites)))
        self.H = np.zeros((ds.T, len(sites)))
        self.V[di, mi] = t["truth"].to_numpy(float)
        self.H[di, mi] = 1.0
        self.lat, self.lon = sites["lat"].to_numpy(float), sites["lon"].to_numpy(float)
        from .data import haversine_km
        self.D = haversine_km(ds.lat[:, None], ds.lon[:, None], self.lat[None, :], self.lon[None, :])
        import hashlib
        h = hashlib.sha256()
        for a in (self.V, self.H, self.lat, self.lon):
            h.update(np.ascontiguousarray(a).tobytes())
        self.fp = h.hexdigest()[:16]          # part of the prediction cache key

    def idw(self, ds, rows, b, power=2.0):
        r, s = ds.di[rows], ds.si[rows]
        us = np.unique(s)
        pos = np.searchsorted(us, s)
        d = np.maximum(self.D[us], IDW_MIN_KM)
        W = np.where((self.D[us] > b if b > 0 else True) & (self.D[us] <= IDW_MAX_KM), d ** -power, 0.0)
        with np.errstate(all="ignore"):
            den = (self.H @ W.T)[r, pos]
            est = (self.V @ W.T)[r, pos] / den
        return est, den > 0


def fold_baselines(ds, fold, tr, te, nb_te, monitors=None, with_kriging=True):
    """{name: prediction for the fold's test rows}. Rows a method cannot reach
    (no usable sensor) fall back to the same-day mean, as the model inputs do."""
    day = nb_te["day_mean"]
    out = {"day_mean": day, "nbr50": nb_te["nbr_pm25_50km"]}
    e, okm = nearest(ds, te, fold.test_pool, fold.b)
    out["nearest"] = np.where(okm, e, day)
    e, okm = idw(ds, te, fold.test_pool, fold.b)
    out["idw"] = np.where(okm, e, day)
    if with_kriging:
        params = fit_variogram(ds, fold.train_sensors, np.unique(ds.di[tr]))
        e, okm = kriging(ds, te, fold.test_pool, fold.b, params)
        out["kriging"] = np.where(okm, e, day)
        out["_variogram"] = params
    if monitors is not None:
        e, okm = monitors.idw(ds, te, fold.b)
        out["epa_idw"] = np.where(okm, e, np.nan)
        etr, oktr = monitors.idw(ds, tr, fold.b)
        good = oktr & np.isfinite(etr)
        if good.sum() > 100:
            A = np.c_[np.ones(good.sum()), etr[good]]
            coef, *_ = np.linalg.lstsq(A, ds.y[tr][good], rcond=None)
            out["epa_idw_fit"] = np.where(okm, coef[0] + coef[1] * e, np.nan)
    return out
