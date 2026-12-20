"""Run protocols for a set of models and reference methods, score them, and
keep the per-row predictions so later comparisons can be paired."""
from __future__ import annotations

import hashlib
import os
import time

import numpy as np

from . import audit, baselines, config as C, metrics, models, protocols
from .features import apply_fill, assemble, fit_fill

BASELINES = ["day_mean", "nearest", "nbr50", "idw", "kriging", "epa_idw", "epa_idw_fit"]


# Bump when the way inputs, fills or reference methods are BUILT changes in a
# way the fingerprints below cannot see (they see data, folds and settings).
CACHE_VERSION = 2


def fingerprint(ds) -> str:
    """Everything about the table that a held-out prediction depends on: the
    target rows, the inputs, the neighbour pool and its readings, the sensor
    positions, the screening and the caps."""
    fp = getattr(ds, "_fp", None)
    if fp is None:
        h = hashlib.sha256()
        for a in (ds.y, ds.si, ds.di, ds.X0, ds.Y, ds.M, ds.pool_ok, ds.in_tx, ds.lat, ds.lon, ds.trainable):
            a = np.ascontiguousarray(a)
            h.update(str(a.dtype).encode() + str(a.shape).encode() + a.tobytes())
        h.update(("|".join(ds.features) + "#" + "|".join(sorted(ds.keep_missing))
                  + "#cap=%r#train_cap=%r" % (ds.cap, ds.train_cap)).encode())
        fp = ds._fp = h.hexdigest()[:16]
    return fp


def folds_fingerprint(folds) -> str:
    """Which sensors and rows each fold trains on, scores and may use as neighbours."""
    h = hashlib.sha256()
    for f in folds:
        h.update(f.label.encode() + repr(float(f.b)).encode())
        for a in (f.test_sensors, f.train_sensors, f.train_pool, f.test_pool, f.train_rows, f.test_rows):
            h.update(b"-" if a is None else np.ascontiguousarray(a).tobytes())
    return h.hexdigest()[:16]


def method_description(ds, method) -> str:
    if method.startswith("baseline:"):
        return baselines.describe(method[9:])
    return models.describe(method, ds.features)


def cache_key(ds, folds, method, monitors=None) -> str:
    """A cached prediction is reused only when the table, the folds and the
    method's settings are all unchanged (and, for the monitor-only reference,
    the monitor values)."""
    text = "v%d|%s|%s|%s" % (CACHE_VERSION, fingerprint(ds), folds_fingerprint(folds), method_description(ds, method))
    if method.startswith("baseline:epa"):
        text += "|" + (monitors.fp if monitors is not None else "no-monitors")
    return hashlib.sha256(text.encode()).hexdigest()[:20]


def _cache_path(ds, proto, method, seed):
    os.makedirs(C.PRED_CACHE, exist_ok=True)
    return os.path.join(C.PRED_CACHE, "%s__%s__%s__s%d.npz" % (ds.name, proto, method.replace("+", "-plus-"), seed))


def load_pred(ds, proto, method, seed=0, folds=None, monitors=None):
    p = _cache_path(ds, proto, method, seed)
    if not os.path.exists(p):
        return None
    z = np.load(p, allow_pickle=False)
    folds = protocols.build(ds, proto, seed=seed) if folds is None else folds
    if str(z["fp"]) != cache_key(ds, folds, method, monitors) or len(z["pred"]) != ds.n:
        return None
    return z["pred"].astype(float)


def save_pred(ds, proto, method, pred, seed=0, folds=None, monitors=None):
    folds = protocols.build(ds, proto, seed=seed) if folds is None else folds
    np.savez_compressed(_cache_path(ds, proto, method, seed), pred=pred.astype(np.float32),
                        fp=np.array(cache_key(ds, folds, method, monitors)))


def _fold_scores(ds, fold_te, p, ok):
    """R2, RMSE and MAE of one method inside each fold (its scored rows only)."""
    out = []
    for label, te in fold_te.items():
        m = te[ok[te]]
        if len(m) < 2:
            continue
        e = p[m] - ds.y[m]
        sst = float(((ds.y[m] - ds.y[m].mean()) ** 2).sum())
        out.append({"fold": label, "n_rows": int(len(m)), "r2": float(1.0 - (e ** 2).sum() / sst) if sst > 0 else None,
                    "rmse": float(np.sqrt((e ** 2).mean())), "mae": float(np.abs(e).mean())})
    return out


def run_protocol(ds, proto, model_names, monitors=None, with_kriging=True, n_boot=C.N_BOOT, seed=0,
                 use_cache=True, check_leaks=True, verbose=True, reference=None):
    """Returns the result block for one protocol. Predictions are NaN on rows
    that the protocol does not score."""
    folds = protocols.build(ds, proto, seed=seed)
    need = [m for m in model_names if not (use_cache and load_pred(ds, proto, m, seed, folds) is not None)]
    base_names = [b for b in BASELINES if (b != "kriging" or with_kriging)
                  and (not b.startswith("epa") or monitors is not None)]
    need_base = [b for b in base_names
                 if not (use_cache and load_pred(ds, proto, "baseline:" + b, seed, folds, monitors) is not None)]
    pred = {m: np.full(ds.n, np.nan) for m in need}
    base = {b: np.full(ds.n, np.nan) for b in need_base}
    fold_info, infos, leak = [], {m: [] for m in need}, {"structural": [], "tripwire": []}
    fold_te, variograms = {}, []
    t0 = time.time()
    for fold in folds:
        tr, te = protocols.fold_rows(ds, fold)
        if not len(tr) or not len(te):
            continue
        fold_te[fold.label] = te
        fold_info.append({"fold": fold.label, "train_rows": int(len(tr)), "test_rows": int(len(te)),
                          "train_sensors": int(len(np.unique(ds.si[tr]))),
                          "test_sensors": int(len(np.unique(ds.si[te]))), "buffer_km": fold.b})
        if not need and not need_base and not check_leaks:
            continue
        Xtr, nb_tr = assemble(ds, tr, fold.train_pool, fold.b)
        Xte, nb_te = assemble(ds, te, fold.test_pool, fold.b, grand=nb_tr["grand"])
        if check_leaks:
            st = audit.structural(ds, fold)
            st["fold"] = fold.label
            leak["structural"].append(st)
            hits = audit.tripwire(ds, Xte, ds.y[te])
            if hits:
                leak["tripwire"].append({"fold": fold.label, "hits": hits})
        if need:
            med = fit_fill(ds, Xtr)
            Xtr_f, Xte_f = apply_fill(Xtr, med), apply_fill(Xte, med)
            for m in need:
                mdl = models.make(m, ds.features).fit(Xtr_f, ds.y[tr], ds.si[tr], days=ds.di[tr])
                pred[m][te] = np.maximum(0.0, mdl.predict(Xte_f))
                infos[m].append(dict(getattr(mdl, "info", {}), fold=fold.label))
        if need_base:
            fb = baselines.fold_baselines(ds, fold, tr, te, nb_te, monitors,
                                          with_kriging="kriging" in need_base)
            for b in need_base:
                if b in fb:
                    base[b][te] = fb[b]
            if "_variogram" in fb:
                variograms.append(dict(zip(("nugget", "partial_sill", "range_km"), fb["_variogram"]), fold=fold.label))
        if verbose:
            print("    %-22s %-10s train %6d  test %6d  %.0fs" % (proto, fold.label, len(tr), len(te),
                                                                   time.time() - t0), flush=True)
    structural_ok = all(s["train_ok"] and s["test_ok"] for s in leak["structural"])
    if check_leaks and proto != "random80_20" and (not structural_ok or leak["tripwire"]):
        raise audit.LeakError("protocol %s: a held-out reading reaches the model inputs: %s"
                              % (proto, [s for s in leak["structural"] if not (s["train_ok"] and s["test_ok"])]
                                 or leak["tripwire"]))
    for m in need:
        save_pred(ds, proto, m, pred[m], seed, folds)
    for b in need_base:
        save_pred(ds, proto, "baseline:" + b, base[b], seed, folds, monitors)
    allp = {m: (pred[m] if m in pred else load_pred(ds, proto, m, seed, folds)) for m in model_names}
    allb = {b: (base[b] if b in base else load_pred(ds, proto, "baseline:" + b, seed, folds, monitors))
            for b in base_names}
    day = allb.get("day_mean")
    res = {"protocol": proto, "dataset": ds.name, "seed": seed, "folds": fold_info, "methods": {},
           "leak_checks": {"structural_ok": structural_ok,
                           "sensors_probed": int(sum(s["probed_sensors"] for s in leak["structural"])),
                           "failures": [s for s in leak["structural"] if not (s["train_ok"] and s["test_ok"])][:3],
                           "tripwire_hits": leak["tripwire"][:3]} if check_leaks else None}
    if variograms:
        res["kriging_variograms"] = variograms
    everything = list(allp.items()) + [("baseline:" + b, v) for b, v in allb.items()]
    sums = {}
    for name, p in everything:
        ok = np.isfinite(p)
        if not ok.any():
            continue
        sums[name] = metrics.site_sums(ds.y[ok], p[ok], ds.si[ok], day[ok] if day is not None else None, ds.S)
        res["methods"][name] = metrics.summarize(sums[name], n_boot, seed)
        res["methods"][name]["per_fold"] = _fold_scores(ds, fold_te, p, ok)
        if name in infos and infos[name]:
            res["methods"][name]["fit_info"] = infos[name]
    if not ds.trainable.all():
        # every day is scored in this table; the rows a model may be trained on
        # (at or below the training cap) are scored separately as well
        res["scored_rows"] = {"all": int(len(ds.y)), "above_train_cap": int((~ds.trainable).sum()),
                              "train_cap": ds.train_cap}
        res["methods_rows_at_or_below_train_cap"] = {}
        for name, p in everything:
            ok = np.isfinite(p) & ds.trainable
            if ok.any():
                res["methods_rows_at_or_below_train_cap"][name] = metrics.summarize(
                    metrics.site_sums(ds.y[ok], p[ok], ds.si[ok], day[ok] if day is not None else None, ds.S),
                    n_boot, seed)
    ref = reference or (model_names[0] if model_names else None)
    if ref in sums:
        res["paired_vs"] = ref
        res["paired"] = {}
        pf_ref = {f["fold"]: f for f in res["methods"][ref]["per_fold"]}
        for name, p in everything:
            if name == ref or name not in sums:
                continue
            ok = np.isfinite(p) & np.isfinite(allp[ref])
            a = metrics.site_sums(ds.y[ok], p[ok], ds.si[ok], day[ok] if day is not None else None, ds.S)
            b_ = metrics.site_sums(ds.y[ok], allp[ref][ok], ds.si[ok], day[ok] if day is not None else None, ds.S)
            res["paired"][name] = metrics.paired(a, b_, n_boot, seed)
            res["paired"][name]["n_rows"] = int(ok.sum())
            # how many folds (regions) agree with the pooled sign: the bootstrap
            # resamples sensors, and sensors in one region share their errors
            fa, fb_ = _fold_scores(ds, fold_te, p, ok), _fold_scores(ds, fold_te, allp[ref], ok)
            fb_ = {f["fold"]: f for f in fb_}
            better = [f["fold"] for f in fa if f["fold"] in fb_ and f["rmse"] < fb_[f["fold"]]["rmse"]]
            res["paired"][name]["folds_with_lower_rmse_than_reference"] = len(better)
            res["paired"][name]["folds_compared"] = len([f for f in fa if f["fold"] in fb_])
    res["seconds"] = round(time.time() - t0, 1)
    return res


def print_table(res, keys=("r2", "rmse", "mae", "bias", "site_rank_r", "skill_vs_day", "recall_17", "recall_35")):
    print("\n%s on %s" % (res["protocol"], res["dataset"]))
    print("  %-22s %7s %s" % ("method", "rows", " ".join("%12s" % k for k in keys)))
    for name, s in res["methods"].items():
        print("  %-22s %7d %s" % (name, s["n_rows"], " ".join(
            "%12s" % ("%.3f" % s[k] if s.get(k) is not None and np.isfinite(s[k]) else "-") for k in keys)))
