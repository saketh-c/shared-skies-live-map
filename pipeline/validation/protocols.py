"""Hold-out designs. Each protocol is a list of folds; each fold says which
sensors and rows are scored, which are trained on, which sensors may serve as
neighbours, and how big the buffer is.

A buffer does two things, and both sides of the fold get it:
  * training loses every sensor within the buffer of any held-out sensor;
  * the neighbour features of training AND test rows ignore every sensor
    within the buffer of the row's own sensor, so the model learns the
    situation it is tested in.

Protocol names
    random80_20            random rows, for comparison only (this is the leaky one)
    loso10                 random groups of sensors held out, no buffer (the published style)
    block_b<km>            spatial blocks held out, buffer <km>
    year                   train through 2024, test 2025 on, same sensors
    season_out             each season held out in turn, same sensors
    block_b<km>_year       place and time together
    city_<name>_live       a city never seen in training, its sensors live as neighbours
    city_<name>_b100       the same city with nothing inside 100 km
    loo_b<km>              buffered leave-one-sensor-out on a sample of sensors (cross-check)
"""
from __future__ import annotations

from dataclasses import dataclass

import hashlib

import numpy as np
from sklearn.cluster import KMeans

from . import config as C
from .data import haversine_km

SEASONS = {"winter": (12, 1, 2), "spring": (3, 4, 5), "summer": (6, 7, 8), "fall": (9, 10, 11)}


@dataclass
class Fold:
    label: str
    test_sensors: np.ndarray            # bool, S
    train_sensors: np.ndarray           # bool, S
    b: float                            # feature buffer, both sides
    train_pool: np.ndarray              # bool, S: neighbours for training rows
    test_pool: np.ndarray               # bool, S: neighbours for test rows
    train_rows: np.ndarray | None = None  # optional extra row masks (time splits)
    test_rows: np.ndarray | None = None


def site_groups(ds, k=C.N_SITE_FOLDS, seed=0):
    tx = np.where(ds.target_ok)[0]
    grp = np.full(ds.S, -1)
    grp[np.random.RandomState(seed).permutation(tx)] = np.arange(len(tx)) % k
    return grp


LAYOUT_MIN_MOVED = 0.10      # a new block layout moves >= 10% of target sensors away from every earlier one
_LAYOUTS = {}


def _partition_key(labels):
    """A partition as a tuple that ignores how k-means numbered the blocks."""
    first = {}
    return tuple(first.setdefault(v, len(first)) for v in labels)


def sensors_moved(a, b, k=C.N_BLOCKS):
    """Sensors in a different block in partition b than in a, after matching
    b's blocks to a's (the matching that keeps the most sensors in place)."""
    from scipy.optimize import linear_sum_assignment
    M = np.zeros((k, k), int)
    np.add.at(M, (np.asarray(a), np.asarray(b)), 1)
    r, c = linear_sum_assignment(-M)
    return int(len(a) - M[r, c].sum())


def block_layout_state(ds, k=C.N_BLOCKS, seed=0, max_states=5000):
    """(random_state, labels) of block layout number `seed`.

    Layout 0 is k-means with 10 restarts and random_state 0, as it always was.
    Layout j >= 1 is the first single-start k-means partition, over
    random_state 1, 2, ..., that puts at least LAYOUT_MIN_MOVED of the target
    sensors in a different block from EVERY earlier layout. A new seed alone is
    not a new layout: with 10 restarts k-means returns the same partition, or
    one a few sensors away, from almost every random_state (on the repaired
    table 85 of 200 states give layout 0 exactly and 103 more move 1 to 4 of
    273 sensors), and a re-check on such a layout checks nothing."""
    tx = np.where(ds.target_ok)[0]
    xy = np.ascontiguousarray(ds.xy[tx])
    key = (hashlib.sha1(xy.tobytes()).hexdigest(), k)
    chosen = _LAYOUTS.setdefault(key, [(0, KMeans(k, n_init=10, random_state=0).fit_predict(xy))])
    need = int(np.ceil(LAYOUT_MIN_MOVED * len(tx)))
    r = chosen[-1][0] + 1 if len(chosen) > 1 else 1
    while len(chosen) <= seed:
        if r >= max_states:
            raise RuntimeError("only %d block layouts %d sensors apart in %d k-means runs" % (len(chosen), need, r))
        lab = KMeans(k, n_init=1, random_state=r).fit_predict(xy)
        if all(sensors_moved(c, lab, k) >= need for _, c in chosen):
            chosen.append((r, lab))
        r += 1
    return chosen[seed]


def block_groups(ds, k=C.N_BLOCKS, seed=0):
    tx = np.where(ds.target_ok)[0]
    grp = np.full(ds.S, -1)
    grp[tx] = block_layout_state(ds, k, seed)[1]
    return grp


def city_sensors(ds, city):
    lat, lon, rad = C.CITIES[city]
    return ds.target_ok & (haversine_km(ds.lat, ds.lon, lat, lon) <= rad)


def _spatial(ds, label, te, b, train_buffer=None, train_rows=None, test_rows=None):
    tb = b if train_buffer is None else train_buffer
    near = te.copy()
    if tb > 0:
        near |= ((ds.DK[:, te] <= tb) & (ds.DK[:, te] >= 0)).any(1)
    return Fold(label, te, ds.target_ok & ~near, float(b), ds.pool_ok & ~te, ds.pool_ok.copy(),
                train_rows, test_rows)


def _grouped(ds, groups, b, tag, train_rows=None, test_rows=None, train_buffer=None):
    return [_spatial(ds, "%s%d" % (tag, k), groups == k, b, train_buffer, train_rows, test_rows)
            for k in range(groups.max() + 1) if (groups == k).any()]


def build(ds, name, seed=0, loo_sample=60):
    yr_tr = ds.year <= C.TRAIN_LAST_YEAR
    yr_te = ds.year > C.TRAIN_LAST_YEAR
    allp, tgt = ds.pool_ok.copy(), ds.target_ok.copy()
    if name == "random80_20":
        # the production recipe: sklearn's split of the Texas target rows, seed 42
        from sklearn.model_selection import train_test_split
        rows = np.where(tgt[ds.si] & ds.trainable)[0]
        _, te_rows = train_test_split(rows, test_size=0.2, random_state=42)
        te = np.zeros(ds.n, bool)
        te[te_rows] = True
        return [Fold("rows", tgt, tgt, 0.0, allp, allp, ~te, te)]
    if name == "loso10":
        return _grouped(ds, site_groups(ds, seed=seed), 0.0, "site")
    if name == "year":
        return [Fold("2025on", tgt, tgt, 0.0, allp, allp, yr_tr, yr_te)]
    if name == "season_out":
        out = []
        for s, months in SEASONS.items():
            m = np.isin(ds.month, months)
            out.append(Fold(s, tgt, tgt, 0.0, allp, allp, ~m, m))
        return out
    if name.startswith("block_b"):
        parts = name.split("_")
        b = float(parts[1][1:])
        g = block_groups(ds, seed=seed)
        if len(parts) == 3 and parts[2] == "year":
            return _grouped(ds, g, b, "block", yr_tr, yr_te)
        return _grouped(ds, g, b, "block")
    if name.startswith("city_"):
        _, city, mode = name.split("_", 2)
        city = city.replace("-", " ")
        te = city_sensors(ds, city)
        if mode == "live":
            return [_spatial(ds, city, te, 0.0, train_buffer=C.CITY_TRAIN_BUFFER_KM)]
        if mode == "b100":
            return [_spatial(ds, city, te, 100.0, train_buffer=C.CITY_TRAIN_BUFFER_KM)]
    if name.startswith("loo_b"):
        b = float(name[5:])
        tx = np.where(tgt)[0]
        pick = np.random.RandomState(seed).choice(tx, size=min(loo_sample, len(tx)), replace=False)
        out = []
        for s in sorted(pick):
            te = np.zeros(ds.S, bool)
            te[s] = True
            out.append(_spatial(ds, "sensor%d" % s, te, b))
        return out
    raise KeyError("unknown protocol %r" % name)


def curve_names(year=False):
    return ["block_b%d%s" % (b, "_year" if year else "") for b in C.BUFFERS_KM]


def city_names():
    return ["city_%s_%s" % (c.replace(" ", "-"), m) for c in C.CITIES for m in ("live", "b100")]


GROUPS = {
    "diagnostics": ["random80_20", "loso10", "year", "season_out"],
    "curve": curve_names(),
    "curve_year": curve_names(year=True),
    "city": city_names(),
}
GROUPS["all"] = GROUPS["diagnostics"] + GROUPS["curve"] + GROUPS["curve_year"] + GROUPS["city"]


def fold_rows(ds, fold):
    """Row indices (into the Dataset's target rows) for one fold."""
    tr = fold.train_sensors[ds.si] & ds.trainable
    te = fold.test_sensors[ds.si]
    if fold.train_rows is not None:
        tr = tr & fold.train_rows
    if fold.test_rows is not None:
        te = te & fold.test_rows
    return np.where(tr)[0], np.where(te)[0]
