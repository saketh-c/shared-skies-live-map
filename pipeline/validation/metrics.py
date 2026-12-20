"""Scores and their uncertainty.

Every score is computed from per-site sums, and the bootstrap resamples SITES
(sensors or monitors), not rows: rows from one site are strongly correlated, so
a row bootstrap would make every interval far too narrow.

Scores
    r2            1 - SSE / SST on the pooled rows
    rmse, mae     ug/m3
    bias          mean(prediction - observation)
    site_rank_r   Spearman correlation between the sites' mean observation and
                  mean prediction: can the method tell dirtier places from
                  cleaner ones (sites with at least MIN_SITE_DAYS scored days)
    site_mean_r   the same with Pearson correlation (the audit quoted this one)
    skill_vs_day  1 - SSE / SSE(statewide same-day average): what the method
                  adds over knowing only what kind of day it is
    recall_<t>    of the days observed at or above t ug/m3, the share predicted
                  at or above t; precision_<t> is the converse
"""
from __future__ import annotations

import numpy as np

from . import config as C

SCORES = ["r2", "rmse", "mae", "bias", "site_rank_r", "site_mean_r", "skill_vs_day"] + \
         ["%s_%g" % (k, t) for t in C.HIGH_DAY for k in ("recall", "precision")]
LOWER_IS_BETTER = {"rmse", "mae"}


def site_sums(y, p, site, day_mean=None, n_sites=None):
    """Per-site sufficient statistics, one row per site id 0..n_sites-1."""
    y, p = np.asarray(y, float), np.asarray(p, float)
    site = np.asarray(site)
    n_sites = int(site.max()) + 1 if n_sites is None else n_sites

    def tot(v):
        return np.bincount(site, weights=v, minlength=n_sites)
    e = p - y
    out = {"n": tot(np.ones(len(y))), "sy": tot(y), "syy": tot(y * y), "sp": tot(p),
           "se": tot(e), "sae": tot(np.abs(e)), "sse": tot(e * e)}
    out["sse_day"] = tot((np.asarray(day_mean, float) - y) ** 2) if day_mean is not None else np.full(n_sites, np.nan)
    for t in C.HIGH_DAY:
        hi, ph = y >= t, p >= t
        out["hi_%g" % t] = tot(hi.astype(float))
        out["ph_%g" % t] = tot(ph.astype(float))
        out["tp_%g" % t] = tot((hi & ph).astype(float))
    return out


def _rank(a):
    order = np.argsort(a, kind="mergesort")
    r = np.empty(len(a))
    r[order] = np.arange(len(a))
    # average ranks for ties
    _, inv, cnt = np.unique(a, return_inverse=True, return_counts=True)
    sums = np.bincount(inv, weights=r)
    return (sums / cnt)[inv]


def spearman(a, b):
    if len(a) < 3:
        return np.nan
    ra, rb = _rank(a), _rank(b)
    sa, sb = ra.std(), rb.std()
    if sa == 0 or sb == 0:
        return np.nan
    return float(((ra - ra.mean()) * (rb - rb.mean())).mean() / (sa * sb))


def scores(S, w=None):
    """Scores from per-site sums S; w = how many times each site is drawn."""
    w = np.ones(len(S["n"])) if w is None else np.asarray(w, float)
    use = S["n"] > 0
    n = float((w * S["n"]).sum())
    if n == 0:
        return {k: np.nan for k in SCORES}
    sy, syy = (w * S["sy"]).sum(), (w * S["syy"]).sum()
    sse = (w * S["sse"]).sum()
    sst = syy - sy * sy / n
    out = {"r2": 1.0 - sse / sst if sst > 0 else np.nan,
           "rmse": float(np.sqrt(sse / n)), "mae": float((w * S["sae"]).sum() / n),
           "bias": float((w * S["se"]).sum() / n)}
    sd = (w * S["sse_day"]).sum()
    out["skill_vs_day"] = 1.0 - sse / sd if np.isfinite(sd) and sd > 0 else np.nan
    ok = use & (S["n"] >= C.MIN_SITE_DAYS) & (w > 0)
    if ok.sum() >= 3:
        rep = np.repeat(np.where(ok)[0], w[ok].astype(int))
        my, mp = (S["sy"] / np.maximum(S["n"], 1))[rep], (S["sp"] / np.maximum(S["n"], 1))[rep]
        out["site_rank_r"] = spearman(my, mp)
        out["site_mean_r"] = float(np.corrcoef(my, mp)[0, 1]) if my.std() > 0 and mp.std() > 0 else np.nan
    else:
        out["site_rank_r"] = out["site_mean_r"] = np.nan
    for t in C.HIGH_DAY:
        hi, ph, tp = (w * S["hi_%g" % t]).sum(), (w * S["ph_%g" % t]).sum(), (w * S["tp_%g" % t]).sum()
        out["recall_%g" % t] = float(tp / hi) if hi > 0 else np.nan
        out["precision_%g" % t] = float(tp / ph) if ph > 0 else np.nan
    return {k: (float(v) if v is not None else np.nan) for k, v in out.items()}


def boot_weights(n_sites_present, present, n_boot=C.N_BOOT, seed=0):
    """Resampling counts: n_boot draws of the present sites, with replacement."""
    rng = np.random.default_rng(seed)
    idx = np.where(present)[0]
    W = np.zeros((n_boot, len(present)))
    draw = rng.integers(0, len(idx), size=(n_boot, len(idx)))
    for b in range(n_boot):
        W[b] = np.bincount(idx[draw[b]], minlength=len(present))
    return W


def summarize(S, n_boot=C.N_BOOT, seed=0):
    """Point scores plus 95% intervals from a bootstrap over sites."""
    present = S["n"] > 0
    point = scores(S)
    point["n_rows"] = int(S["n"].sum())
    point["n_sites"] = int(present.sum())
    if n_boot and present.sum() >= 5:
        W = boot_weights(None, present, n_boot, seed)
        reps = [scores(S, W[b]) for b in range(n_boot)]
        ci = {}
        for k in SCORES:
            v = np.array([r[k] for r in reps], float)
            v = v[np.isfinite(v)]
            ci[k] = [float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5))] if len(v) > 20 else None
        point["ci95"] = ci
    return point


def paired(S_a, S_b, n_boot=C.N_BOOT, seed=0, keys=("r2", "rmse", "mae", "site_rank_r", "skill_vs_day")):
    """Score(a) - score(b) with a 95% interval, resampling the same sites for both."""
    present = (S_a["n"] > 0) & (S_b["n"] > 0)
    a0, b0 = scores(S_a), scores(S_b)
    W = boot_weights(None, present, n_boot, seed)
    out = {}
    diffs = {k: [] for k in keys}
    for b in range(n_boot):
        ra, rb = scores(S_a, W[b]), scores(S_b, W[b])
        for k in keys:
            diffs[k].append(ra[k] - rb[k])
    for k in keys:
        v = np.array(diffs[k], float)
        v = v[np.isfinite(v)]
        lo, hi = (np.percentile(v, [2.5, 97.5]) if len(v) > 20 else (np.nan, np.nan))
        out[k] = {"a": a0[k], "b": b0[k], "diff": a0[k] - b0[k], "ci95": [float(lo), float(hi)],
                  "excludes_zero": bool(lo > 0 or hi < 0) if np.isfinite(lo) else False}
    out["n_sites"] = int(present.sum())
    return out
