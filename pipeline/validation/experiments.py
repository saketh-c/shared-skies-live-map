"""Model and feature experiments on the repaired table (Phases 3 and 4).

A configuration is a feature list plus a model. Every configuration is built
from the same rows of the same table, so held-out predictions line up row by
row with the reference and a gain can be paired sensor by sensor.

    python -m pipeline.validation.experiments models                 # Phase 3: which model to ship
    python -m pipeline.validation.experiments ej --model rf300       # Phase 3: source-proximity ablation, information only
    python -m pipeline.validation.experiments phase4 --model rf300   # Phase 4: the preregistered list
    python -m pipeline.validation.experiments layouts --model rf300 --names idw_input

The Phase 4 list and its decision rule are fixed in
docs/validation/PREREGISTRATION.md, which was committed before any of the
configurations was run. Nothing here changes the model the live map serves.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np
import pandas as pd

from . import analysis, config as C, datasets, metrics, monitors, protocols, provenance, run
from .data import Dataset, haversine_km

STATIC_SENSORS = os.path.join(C.PIPE, "static_covariates_sensors.parquet")
STATIC_MONITORS = os.path.join(C.PIPE, "static_covariates_monitors.parquet")
TRACTS = os.path.join(C.ROOT, "backend", "static", "tract_lookup.parquet")

STATIC = {
    "roads": ["st_road_km_1km", "st_road_km_5km"],
    "nei": ["st_nei_pm25_5km", "st_nei_pm25_20km"],
    "elevation": ["st_elev"],
    "impervious": ["st_imperv_1km"],
    "population": ["st_pop_density"],
}
ALL_STATIC = [c for cols in STATIC.values() for c in cols]
LATLON = ["latitude", "longitude"]
IDW = ["idw_pm25"]


def _without(features, drop):
    return [f for f in features if f not in drop]


# name, features, model suffix, what it is. The first entry is the reference.
PHASE4 = [
    ("reference", list(C.FEATURES), "", "the 30 inputs of the production model"),
    ("roads", C.FEATURES + STATIC["roads"], "", "plus km of primary and secondary road within 1 and 5 km"),
    ("nei", C.FEATURES + STATIC["nei"], "", "plus NEI 2020 point-source PM2.5 emissions within 5 and 20 km"),
    ("elevation", C.FEATURES + STATIC["elevation"], "", "plus surface elevation"),
    ("impervious", C.FEATURES + STATIC["impervious"], "", "plus NLCD 2021 impervious surface, about 1 km mean"),
    ("population", C.FEATURES + STATIC["population"], "",
     "plus population density of the census tract (a head count, not a demographic share; flagged for the authors)"),
    ("all_static", C.FEATURES + ALL_STATIC, "", "plus all five static groups"),
    ("no_latlon", _without(C.FEATURES, LATLON), "", "without raw latitude and longitude"),
    ("no_latlon_all_static", _without(C.FEATURES, LATLON) + ALL_STATIC, "",
     "without raw latitude and longitude, plus all five static groups"),
    ("residual_target", list(C.FEATURES), "+resid",
     "same inputs; the model predicts the difference from the 50 km neighbour average"),
    ("idw_input", C.FEATURES + IDW, "",
     "plus the inverse-distance interpolation of the usable sensors as one more input"),
]
# Counted against the cap of 12 and reported, although it could not be run.
PHASE4_NOT_RUN = [
    ("satellite", "MAIAC aerosol optical depth at 1 km and TEMPO NO2 (2023 on)"),
]
MON_BUFFERS = (0, 25, 50)
DECISION_PROTOCOL = "block_b50"
REPORT_PROTOCOLS = ("block_b25", "block_b50")

# Phase 3: simplest first. One model before a blend; among single models the
# order the brief gives (forest, then LightGBM), fewer trees and the plain
# squared-error loss before their alternatives.
SIMPLICITY = ["rf80", "rf300", "lgbm_l2", "lgbm", "xgb_l2", "xgb", "cat", "blend4"]


# ── frames ───────────────────────────────────────────────────────────────────
def frame_with_extras(ej=False) -> pd.DataFrame:
    """The repaired table with the static layers joined on by sensor (and, for
    the information-only ablation, the four EJScreen source-proximity columns
    of the nearest census-tract centroid, which is how production joined them).
    Row order is the table's, so predictions line up with the plain v4 table."""
    df = datasets.frame("v4")
    n = len(df)
    st = pd.read_parquet(STATIC_SENSORS)
    df["_pid"] = df["sensor_id"].astype(str)
    df = df.merge(st.rename(columns={"point_id": "_pid"})[["_pid"] + ALL_STATIC], on="_pid", how="left",
                  validate="many_to_one")
    if len(df) != n:
        raise RuntimeError("joining the static layers changed the number of rows")
    tx = df["in_tx"].to_numpy(bool)
    gaps = df.loc[tx, ALL_STATIC].isna().sum()
    if gaps.any():
        raise RuntimeError("static layers are missing at Texas sensors: %s" % gaps[gaps > 0].to_dict())
    if ej:
        t = pd.read_parquet(TRACTS)
        s = df.drop_duplicates("_pid")[["_pid", "latitude", "longitude"]]
        d = haversine_km(s["latitude"].to_numpy()[:, None], s["longitude"].to_numpy()[:, None],
                         t["lat"].to_numpy()[None, :], t["lon"].to_numpy()[None, :])
        near = d.argmin(1)
        add = pd.DataFrame({c: t[c].to_numpy()[near] for c in C.EJ_PHYSICAL})
        add["_pid"] = s["_pid"].to_numpy()
        df = df.merge(add, on="_pid", how="left", validate="many_to_one")
    return df.drop(columns="_pid")


def monitor_statics() -> pd.DataFrame:
    return pd.read_parquet(STATIC_MONITORS).set_index("point_id")[ALL_STATIC]


def _dataset(frame, name, features, allow=()):
    """The reference keeps the name "v4" so its predictions are shared with
    every other run on the repaired table (same rows, same inputs, same key)."""
    if list(features) == list(C.FEATURES):
        return Dataset(frame, "v4", features=features)
    return Dataset(frame, "v4@" + name, features=features, allow_features=allow)


# ── sensors: one configuration against the reference ─────────────────────────
def _fold_rows(ds, proto, seed):
    out = {}
    for fold in protocols.build(ds, proto, seed=seed):
        tr, te = protocols.fold_rows(ds, fold)
        if len(tr) and len(te):
            out[fold.label] = te
    return out


def _predictions(ds, proto, model, seed, n_boot, verbose):
    p = run.load_pred(ds, proto, model, seed)
    if p is None:
        run.run_protocol(ds, proto, [model], monitors=None, with_kriging=False, n_boot=0, seed=seed,
                         verbose=verbose, reference=model)
        p = run.load_pred(ds, proto, model, seed)
    return p


def compare_on_sensors(ds_ref, model_ref, ds, model, proto, seed=0, n_boot=C.N_BOOT, verbose=False):
    """Scores of (ds, model) and of the reference on the rows both score, and
    the paired difference configuration - reference."""
    if not (np.array_equal(ds.si, ds_ref.si) and np.array_equal(ds.di, ds_ref.di) and np.array_equal(ds.y, ds_ref.y)):
        raise RuntimeError("the configuration and the reference do not have the same rows")
    p_ref = _predictions(ds_ref, proto, model_ref, seed, n_boot, verbose)
    p = _predictions(ds, proto, model, seed, n_boot, verbose)
    day = run.load_pred(ds_ref, proto, "baseline:day_mean", seed)
    if day is None:
        run.run_protocol(ds_ref, proto, [model_ref], monitors=None, with_kriging=False, n_boot=0, seed=seed,
                         verbose=False, reference=model_ref)
        day = run.load_pred(ds_ref, proto, "baseline:day_mean", seed)
    ok = np.isfinite(p) & np.isfinite(p_ref)
    a = metrics.site_sums(ds.y[ok], p[ok], ds.si[ok], day[ok], ds.S)
    b = metrics.site_sums(ds.y[ok], p_ref[ok], ds.si[ok], day[ok], ds.S)
    fold_te = _fold_rows(ds_ref, proto, seed)
    fa = {f["fold"]: f for f in run._fold_scores(ds, fold_te, p, ok)}
    fb = {f["fold"]: f for f in run._fold_scores(ds, fold_te, p_ref, ok)}
    both = [k for k in fa if k in fb]
    return {"rows": int(ok.sum()),
            "scores": metrics.summarize(a, n_boot, seed),
            "reference_scores": metrics.summarize(b, n_boot, seed),
            "minus_reference": metrics.paired(a, b, n_boot, seed),
            "folds_compared": len(both),
            "folds_with_lower_rmse_than_reference": int(sum(fa[k]["rmse"] < fb[k]["rmse"] for k in both))}


# ── EPA monitors: one configuration against the reference ────────────────────
def monitor_estimates(ds, frame, model, n_boot, seed, site_features, with_refs=False):
    """Model values at the monitor-days for every monitor buffer."""
    mon = monitors.Monitors(ds, frame, pool="all", site_features=site_features)
    est = {}
    for b in MON_BUFFERS:
        est[b], _, _ = monitors.predict(ds, mon, model, b)
    return mon, est


def compare_at_monitors(mon_ref, est_ref, mon, est, n_boot=C.N_BOOT, seed=0):
    out = {}
    for b in MON_BUFFERS:
        both = np.isfinite(est[b]) & np.isfinite(est_ref[b])
        sa, line = monitors.site_stats(mon, est[b], rows=both)
        sb, _ = monitors.site_stats(mon_ref, est_ref[b], rows=both)
        if not sa or not sb:
            continue
        blk = {"line": line}
        for kind in sb:
            if kind not in sa:
                continue
            blk[kind] = {"scores": metrics.summarize(sa[kind], n_boot, seed),
                         "reference_scores": metrics.summarize(sb[kind], n_boot, seed),
                         "minus_reference": metrics.paired(sa[kind], sb[kind], n_boot, seed,
                                                           keys=("r2", "rmse", "mae", "site_rank_r"))}
        out[str(b)] = blk
    return out


# ── the preregistered rule ───────────────────────────────────────────────────
RULE = {
    "primary": "on %s the paired bootstrap 95%% interval of R2(configuration) - R2(reference) "
               "lies entirely above zero" % DECISION_PROTOCOL,
    "guard": "at Texas EPA monitors from %d on (model trained on sensors through %d, value rescaled by one "
             "line fitted on earlier monitor-days) the configuration's MAE is not higher than the "
             "reference's, both with every sensor available and with sensors within 50 km of the monitor "
             "removed" % (C.TRAIN_LAST_YEAR + 1, C.TRAIN_LAST_YEAR),
    "kept": "only if both hold",
}


def decide(sensors_block, monitors_block):
    g = sensors_block[DECISION_PROTOCOL]["minus_reference"]["r2"]
    primary = bool(np.isfinite(g["ci95"][0]) and g["ci95"][0] > 0)
    guard_parts = {}
    for b in ("0", "50"):
        d = monitors_block.get(b, {}).get("rescaled", {}).get("minus_reference", {}).get("mae", {}).get("diff")
        guard_parts[b] = None if d is None else bool(d <= 0)
    guard = all(v is True for v in guard_parts.values())
    return {"primary_gain_interval_above_zero": primary,
            "mae_not_higher_at_monitors": guard_parts,
            "not_worse_at_monitors": guard,
            "kept": bool(primary and guard)}


def run_phase4(model, seed=0, n_boot=C.N_BOOT, only=None, verbose=True, out="phase4_configurations.json"):
    frame = frame_with_extras()
    sf = monitor_statics()
    ref_name, ref_feats, ref_suffix, ref_what = PHASE4[0]
    ds_ref = _dataset(frame, ref_name, ref_feats)
    mon_ref, est_ref = monitor_estimates(ds_ref, frame, model + ref_suffix, n_boot, seed, sf)
    path = os.path.join(C.RESULTS, out)
    doc = json.load(open(path)) if os.path.exists(path) else {}
    doc.update({"written_by": "python -m pipeline.validation.experiments phase4", **provenance.stamp(),
                "preregistration": "docs/validation/PREREGISTRATION.md",
                "dataset": "v4", "model": model, "seed": seed, "n_boot": n_boot, "rule": RULE,
                "decision_protocol": DECISION_PROTOCOL, "monitor_buffers_km": list(MON_BUFFERS),
                "cap_on_configurations": 12,
                "configurations_counted": len(PHASE4) + len(PHASE4_NOT_RUN)})
    doc.setdefault("configurations", {})
    doc["configurations"][ref_name] = {"what": ref_what, "model": model + ref_suffix, "n_features": len(ref_feats),
                                       "is_reference": True}
    for name, feats, suffix, what in PHASE4[1:]:
        if only and name not in only:
            continue
        ds = _dataset(frame, name, feats)
        mdl = model + suffix
        blk = {"what": what, "model": mdl, "n_features": len(feats),
               "added": [f for f in feats if f not in ref_feats],
               "removed": [f for f in ref_feats if f not in feats], "sensors": {}}
        for proto in REPORT_PROTOCOLS:
            blk["sensors"][proto] = compare_on_sensors(ds_ref, model + ref_suffix, ds, mdl, proto, seed, n_boot, verbose)
        mon, est = monitor_estimates(ds, frame, mdl, n_boot, seed, sf)
        blk["epa_monitors"] = compare_at_monitors(mon_ref, est_ref, mon, est, n_boot, seed)
        blk["decision"] = decide(blk["sensors"], blk["epa_monitors"])
        doc["configurations"][name] = blk
        os.makedirs(C.RESULTS, exist_ok=True)
        with open(path, "w") as f:
            json.dump(doc, f, indent=1)
        if verbose:
            _print_row(name, blk)
    return doc, path


def _print_row(name, blk):
    g = blk["sensors"][DECISION_PROTOCOL]["minus_reference"]["r2"]
    g25 = blk["sensors"]["block_b25"]["minus_reference"]["r2"] if "block_b25" in blk["sensors"] else None
    m = blk.get("epa_monitors", {})

    def mae(b):
        d = m.get(b, {}).get("rescaled", {}).get("minus_reference", {}).get("mae")
        return "%+.3f [%+.3f, %+.3f]" % (d["diff"], *d["ci95"]) if d else "-"
    print("  %-22s 50 km dR2 %+.4f [%+.4f, %+.4f]  25 km %s  | monitor dMAE 0 km %s, 50 km %s  -> %s" % (
        name, g["diff"], *g["ci95"], "%+.4f" % g25["diff"] if g25 else "-", mae("0"), mae("50"),
        ("KEPT" if blk["decision"]["kept"] else "not kept") if "decision" in blk else ""), flush=True)


def run_layouts(model, names, seeds=(1, 2, 3, 4), n_boot=C.N_BOOT, out="phase4_configurations.json", verbose=True):
    """Re-run the decision protocol on other block layouts for the named
    configurations (the preregistered check on anything that passes)."""
    frame = frame_with_extras()
    table = {c[0]: c for c in PHASE4}
    ref_name, ref_feats, ref_suffix, _ = PHASE4[0]
    ds_ref = _dataset(frame, ref_name, ref_feats)
    path = os.path.join(C.RESULTS, out)
    doc = json.load(open(path))
    for name in names:
        _, feats, suffix, _ = table[name]
        ds = _dataset(frame, name, feats)
        res = {}
        for s in seeds:
            c = compare_on_sensors(ds_ref, model + ref_suffix, ds, model + suffix, DECISION_PROTOCOL, s, n_boot, verbose)
            res[str(s)] = {"block_layout_random_state": protocols.block_layout_state(ds, seed=s)[0],
                           "r2": c["scores"]["r2"], "reference_r2": c["reference_scores"]["r2"],
                           "minus_reference_r2": c["minus_reference"]["r2"],
                           "folds_with_lower_rmse_than_reference": c["folds_with_lower_rmse_than_reference"],
                           "folds_compared": c["folds_compared"]}
            if verbose:
                g = c["minus_reference"]["r2"]
                print("  %-22s block layout %d: dR2 %+.4f [%+.4f, %+.4f]" % (name, s, g["diff"], *g["ci95"]), flush=True)
        blk = doc["configurations"][name]
        old = blk.get("other_block_layouts")
        if old and any("block_layout_random_state" not in v for v in old.values()):
            blk["other_block_layouts_superseded"] = {
                "why": "seeds 2, 3 and 4 gave the same k-means partition as seed 0, so only seed 1 "
                       "was another layout; replaced by layouts that each put at least 10% of the "
                       "target sensors in other blocks than every earlier one (protocols.block_layout_state)",
                "results": old}
        blk["other_block_layouts"] = res
        gains = [v["minus_reference_r2"]["diff"] for v in res.values()]
        blk["decision"]["gain_positive_on_every_other_layout"] = bool(all(g > 0 for g in gains))
        dec = blk["decision"]           # recomputed from its parts, so a re-run gives the same answer
        dec["kept"] = bool(dec["primary_gain_interval_above_zero"] and dec["not_worse_at_monitors"]
                           and dec["gain_positive_on_every_other_layout"])
        with open(path, "w") as f:
            json.dump(doc, f, indent=1)
    return doc, path


# ── Phase 3: EJScreen source-proximity inputs, information only ──────────────
def run_ej(model, protos=("block_b50", "block_b25", "loso10"), seed=0, n_boot=C.N_BOOT, verbose=True):
    frame = frame_with_extras(ej=True)
    ds_ref = _dataset(frame, "reference", list(C.FEATURES))
    ds = Dataset(frame, "v4@ej_physical", features=C.FEATURES + C.EJ_PHYSICAL, allow_features=C.EJ_PHYSICAL)
    out = {"written_by": "python -m pipeline.validation.experiments ej", **provenance.stamp(),
           "dataset": "v4", "model": model,
           "seed": seed, "n_boot": n_boot,
           "information_only": "these four inputs stay out of the model whatever this shows",
           "added": list(C.EJ_PHYSICAL),
           "joined_as": "value of the nearest census-tract centroid (backend/static/tract_lookup.parquet), "
                        "as the production table joined them",
           "protocols": {}}
    for proto in protos:
        out["protocols"][proto] = compare_on_sensors(ds_ref, model, ds, model, proto, seed, n_boot, verbose)
        g = out["protocols"][proto]["minus_reference"]["r2"]
        if verbose:
            print("  %-12s with the four source-proximity inputs: dR2 %+.4f [%+.4f, %+.4f]" % (
                proto, g["diff"], *g["ci95"]), flush=True)
    return out, analysis.write_json(out, "ej_physical_ablation.json")


# ── Phase 3: which model to ship ─────────────────────────────────────────────
def choose_model(candidates=None, proto=DECISION_PROTOCOL, also=("block_b25",), seed=0, n_boot=C.N_BOOT):
    """The simplest model whose score is within the bootstrap noise of the best
    one on the 50 km protocol. Every candidate must have been run already
    (cli run --dataset v4 ...): this only reads their held-out predictions."""
    ds = datasets.get("v4")
    cands = [m for m in SIMPLICITY if candidates is None or m in candidates]

    def table(pr):
        P = {m: run.load_pred(ds, pr, m, seed) for m in cands}
        P = {m: p for m, p in P.items() if p is not None}
        if not P:
            return None
        day = run.load_pred(ds, pr, "baseline:day_mean", seed)
        ok = np.ones(ds.n, bool)
        for p in P.values():
            ok &= np.isfinite(p)
        S = {m: metrics.site_sums(ds.y[ok], p[ok], ds.si[ok], day[ok] if day is not None else None, ds.S)
             for m, p in P.items()}
        point = {m: metrics.scores(S[m]) for m in S}
        best = max(point, key=lambda m: point[m]["r2"])
        rows = {}
        for m in S:
            row = {"scores": metrics.summarize(S[m], n_boot, seed)}
            if m != best:
                row["minus_best"] = metrics.paired(S[m], S[best], n_boot, seed)
                hi = row["minus_best"]["r2"]["ci95"][1]
                row["within_noise_of_best"] = bool(np.isfinite(hi) and hi >= 0)
            else:
                row["within_noise_of_best"] = True
            rows[m] = row
        pairs = {}
        for a, b, what in (("lgbm", "lgbm_l2", "Huber minus squared error, LightGBM"),
                           ("xgb", "xgb_l2", "pseudo-Huber minus squared error, XGBoost"),
                           ("lgbm", "lgbm_rowstop", "stopping on held-out sensors minus stopping on the last rows, LightGBM")):
            pa, pb = run.load_pred(ds, pr, a, seed), run.load_pred(ds, pr, b, seed)
            if pa is None or pb is None:
                continue
            k = np.isfinite(pa) & np.isfinite(pb)
            sa = metrics.site_sums(ds.y[k], pa[k], ds.si[k], day[k] if day is not None else None, ds.S)
            sb = metrics.site_sums(ds.y[k], pb[k], ds.si[k], day[k] if day is not None else None, ds.S)
            pairs["%s_minus_%s" % (a, b)] = dict(metrics.paired(sa, sb, n_boot, seed), what=what)
        return {"rows": int(ok.sum()), "best": best, "candidates": rows, "pairs": pairs}

    main = table(proto)
    if main is None:
        raise SystemExit("no candidate has predictions for %s; run them first" % proto)
    chosen = next(m for m in cands if m in main["candidates"] and main["candidates"][m]["within_noise_of_best"])
    out = {"written_by": "python -m pipeline.validation.experiments models", **provenance.stamp(),
           "dataset": "v4", "seed": seed,
           "n_boot": n_boot, "rule": "the simplest model whose paired 95%% interval against the best one "
                                     "on %s reaches zero" % proto,
           "simplicity_order": cands, "decision_protocol": proto, "chosen": chosen, proto: main,
           "candidates_missing": [m for m in cands if m not in main["candidates"]]}
    for pr in also:
        t = table(pr)
        if t:
            out[pr] = t
    return out, analysis.write_json(out, "phase3_model_choice.json")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m pipeline.validation.experiments", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("models", help="Phase 3: the simplest model within noise of the best")
    m.add_argument("--candidates", nargs="*")
    e = sub.add_parser("ej", help="Phase 3: source-proximity inputs under the buffered protocol, information only")
    e.add_argument("--model", required=True)
    p = sub.add_parser("phase4", help="Phase 4: the preregistered configurations")
    p.add_argument("--model", required=True)
    p.add_argument("--only", nargs="*")
    lo = sub.add_parser("layouts", help="Phase 4: re-run named configurations on other block layouts")
    lo.add_argument("--model", required=True)
    lo.add_argument("--names", nargs="+", required=True)
    for s in (m, e, p, lo):
        s.add_argument("--n-boot", type=int, default=C.N_BOOT)
    a = ap.parse_args(argv)
    if a.cmd == "models":
        out, path = choose_model(a.candidates, n_boot=a.n_boot)
        t = out[out["decision_protocol"]]
        for name, row in t["candidates"].items():
            d = row.get("minus_best", {}).get("r2")
            print("  %-10s R2 %.4f  rmse %.3f  %s%s" % (
                name, row["scores"]["r2"], row["scores"]["rmse"],
                "minus best %+.4f [%+.4f, %+.4f]" % (d["diff"], *d["ci95"]) if d else "best",
                "" if row["within_noise_of_best"] else "  (outside noise)"))
        print("chosen:", out["chosen"])
    elif a.cmd == "ej":
        _, path = run_ej(a.model, n_boot=a.n_boot)
    elif a.cmd == "phase4":
        _, path = run_phase4(a.model, n_boot=a.n_boot, only=a.only)
    else:
        _, path = run_layouts(a.model, a.names, n_boot=a.n_boot)
    print("wrote", os.path.relpath(path, C.ROOT))


if __name__ == "__main__":
    sys.exit(main())
