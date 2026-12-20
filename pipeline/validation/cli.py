"""Command line for the validation harness. Run from the repo root.

    python -m pipeline.validation.cli run --dataset v4 --models rf80 lgbm \\
        --protocols curve diagnostics --out v4_main
    python -m pipeline.validation.cli correlation --dataset v4
    python -m pipeline.validation.cli population --dataset v4
    python -m pipeline.validation.cli weighted --results v4_main --dataset v4
    python -m pipeline.validation.cli figures --results v4_main

Protocol groups: diagnostics, curve, curve_year, city, all (see protocols.py);
single protocol names work too. Every number lands in docs/validation/results/.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys

import numpy as np

from . import analysis, config as C, datasets, metrics, protocols, provenance, run


def _expand(names):
    out = []
    for n in names:
        out.extend(protocols.GROUPS.get(n, [n]))
    return list(dict.fromkeys(out))


def _meta():
    import lightgbm, sklearn, xgboost
    return {"written_by": "python -m pipeline.validation.cli", **provenance.stamp(),
            "python": platform.python_version(), "numpy": np.__version__, "sklearn": sklearn.__version__,
            "lightgbm": lightgbm.__version__, "xgboost": xgboost.__version__,
            "pm25_train_cap": C.PM25_TRAIN_CAP, "n_boot": C.N_BOOT,
            "screening": {"min_std": C.QC_MIN_STD, "max_median": C.QC_MAX_MEDIAN, "min_days": C.QC_MIN_DAYS}}


def _stamp(cmd, **inputs):
    """Provenance of a summary file: the command, the state of the repository,
    and the provenance of the results files it was computed from."""
    out = {"written_by": "python -m pipeline.validation.cli " + cmd, **provenance.stamp()}
    if inputs:
        out["inputs"] = inputs
    return out


def _made_at(doc):
    """The provenance a results file records for itself (None if it records none)."""
    m = doc.get("meta") or {}
    return {k: m.get(k) for k in ("git_commit_at_run", "uncommitted_source_files_at_run")} if m else None


def _results_path(name):
    os.makedirs(C.RESULTS, exist_ok=True)
    return os.path.join(C.RESULTS, name if name.endswith(".json") else name + ".json")


def _load_monitors(ds, path):
    if not path:
        default = os.path.join(C.PIPE, "validation", "data", "monitor_truth.parquet")
        path = default if os.path.exists(default) else None
    if not path:
        return None
    import pandas as pd
    from .baselines import MonitorField
    return MonitorField(ds, pd.read_parquet(path))


def cmd_run(a):
    ds = datasets.get(a.dataset)
    path = _results_path(a.out)
    doc = json.load(open(path)) if os.path.exists(path) else {"protocols": {}}
    doc["meta"] = _meta()
    doc["dataset"] = ds.describe()
    doc["features"] = ds.features
    mon = None if a.no_monitors else _load_monitors(ds, a.monitors)
    doc["meta"]["epa_monitor_baseline"] = mon is not None
    doc["meta"]["block_layout_random_state"] = protocols.block_layout_state(ds, seed=a.seed)[0]
    for proto in _expand(a.protocols):
        res = run.run_protocol(ds, proto, a.models, monitors=mon, with_kriging=not a.no_kriging,
                               n_boot=a.n_boot, seed=a.seed, use_cache=not a.no_cache,
                               check_leaks=not a.no_leak_checks, reference=a.reference)
        # doc["meta"] describes the latest run only; each block says when it was computed
        res["made_at"] = provenance.stamp()
        old = doc["protocols"].get(proto)
        if old and old.get("dataset") == res["dataset"] and old.get("seed") == res["seed"]:
            keep = {k: v for k, v in old["methods"].items() if k not in res["methods"]}
            res["methods"] = dict(keep, **res["methods"])
            if keep:   # scores kept from an earlier run of this protocol, which may be older code
                res["carried_over"] = {"methods": sorted(keep), "made_at": old.get("made_at"),
                                       "earlier": old.get("carried_over")}
        doc["protocols"][proto] = res
        run.print_table(res)
        with open(path, "w") as f:
            json.dump(doc, f, indent=1)
    print("\nwrote", os.path.relpath(path, C.ROOT))


def cmd_correlation(a):
    ds = datasets.get(a.dataset)
    out = analysis.sensor_correlation(ds, max_pm=a.max_pm)
    out["meta"] = _stamp("correlation")
    tag = "" if a.max_pm is None else "_max%g" % a.max_pm
    p = analysis.write_json(out, "sensor_correlation_%s%s.json" % (a.dataset, tag))
    for b in out["bins"]:
        print("  %4d-%-4d km  pairs %6d  median r %.3f" % (b["km_from"], b["km_to"], b["pairs"], b["median_r"]))
    print("wrote", os.path.relpath(p, C.ROOT))


def cmd_seeds(a):
    docs, made = {}, {}
    for name in a.results:
        d = json.load(open(_results_path(name)))
        seeds = {p["seed"] for p in d["protocols"].values() if "seed" in p}
        if len(seeds) != 1:
            raise SystemExit("%s mixes seeds %s" % (name, sorted(seeds)))
        docs[seeds.pop()] = d
        made[name] = _made_at(d)
    names = protocols.curve_names() + protocols.curve_names(year=True)
    # Two runs on one partition have the same held-out rows in every block.
    layout = {s: tuple(sorted(f["test_rows"] for f in d["protocols"]["block_b50"]["folds"]))
              for s, d in docs.items()}
    if len(set(layout.values())) != len(layout):
        raise SystemExit("some of these results share a block layout (seeds %s); re-run them with the "
                         "current protocols.block_layout_state" % sorted(layout))
    states = {s: d["meta"].get("block_layout_random_state") for s, d in docs.items()}
    out = analysis.seed_robustness(docs, a.methods, names)
    out["results_files"] = a.results
    out["layout_random_state"] = {str(s): r for s, r in sorted(states.items())}
    out["note"] = ("each seed is a different k-means block partition (protocols.block_layout_state) "
                   "and its own bootstrap draws; models and reference methods are otherwise identical")
    out["meta"] = _stamp("seeds", **made)
    p = analysis.write_json(out, "block_seed_robustness_%s.json" % a.results[0])
    for n, ms in out["protocols"].items():
        print("  %-18s %s" % (n, "  ".join("%s %.3f [%.3f, %.3f]" % (m, v["mean"], v["min"], v["max"])
                                           for m, v in ms.items())))
    print("wrote", os.path.relpath(p, C.ROOT))


def cmd_population(a):
    ds = datasets.get(a.dataset)
    out = analysis.population_distance(ds)
    out["meta"] = _stamp("population")
    p = analysis.write_json(out, "population_distance_%s.json" % a.dataset)
    print(json.dumps(out["share_within_km"], indent=1))
    print("wrote", os.path.relpath(p, C.ROOT))


def cmd_weighted(a):
    ds = datasets.get(a.dataset)
    pop = json.load(open(_results_path("population_distance_%s" % a.dataset)))
    doc = json.load(open(_results_path(a.results)))
    methods = a.methods or [m for m in doc["protocols"]["block_b0"]["methods"]]
    out = {"dataset": a.dataset, "population_shares": pop["bin_shares"], "methods": {}}
    for suffix, key in (("", "curve"), ("_year", "curve_year")):
        names = protocols.curve_names(year=bool(suffix))
        if not all(n in doc["protocols"] for n in names):
            continue
        out[key] = {}
        for m in methods:
            sums = {}
            for b, n in zip(C.BUFFERS_KM, names):
                p = run.load_pred(ds, n, m, a.seed)
                day = run.load_pred(ds, n, "baseline:day_mean", a.seed)
                if p is None:
                    sums = None
                    break
                ok = np.isfinite(p)
                sums[b] = metrics.site_sums(ds.y[ok], p[ok], ds.si[ok], day[ok] if day is not None else None, ds.S)
            if sums:
                out[key][m] = analysis.weighted_curve(sums, pop["bin_shares"], a.n_boot, a.seed)
                print(key, m, json.dumps({t: {k: round(v, 3) for k, v in out[key][m][t].items() if k != "ci95"}
                                          for t in ("optimistic", "conservative")}))
    out["meta"] = _stamp("weighted", **{a.results: _made_at(doc),
                                        "population_distance_%s" % a.dataset: pop.get("meta")})
    out["meta"]["predictions"] = "read from the prediction cache, which the run that wrote %s fills" % a.results
    p = analysis.write_json(out, "deployment_weighted_%s.json" % a.results)
    print("wrote", os.path.relpath(p, C.ROOT))


def cmd_monitors(a):
    from . import monitors
    ds, frame = datasets.get_with_frame(a.dataset)
    path = _results_path(a.out)
    doc = json.load(open(path)) if os.path.exists(path) else {"protocols": {}}
    doc.setdefault("meta", _meta())
    doc.setdefault("dataset", ds.describe())
    doc.setdefault("features", ds.features)
    res = monitors.run(ds, frame, a.models, buffers=tuple(a.buffers), with_kriging=not a.no_kriging,
                       train_through=None if a.all_years else C.TRAIN_LAST_YEAR,
                       n_boot=a.n_boot, seed=a.seed, reference=a.reference, pool=a.pool)
    res["made_at"] = provenance.stamp()    # doc["meta"] may be an earlier run's
    doc["protocols"]["epa_monitors" + ("_all_years" if a.all_years else "")] = res
    with open(path, "w") as f:
        json.dump(doc, f, indent=1)
    print("\nwrote", os.path.relpath(path, C.ROOT))


def cmd_compare(a):
    da, db = datasets.get(a.a), datasets.get(a.b)
    out = {"model": a.model, "protocols": {}}
    for proto in _expand(a.protocols):
        pa, pb = run.load_pred(da, proto, a.model, a.seed), run.load_pred(db, proto, a.model, a.seed)
        if pa is None or pb is None:
            print("  %s: run both tables first" % proto)
            continue
        day = run.load_pred(db, proto, "baseline:day_mean", a.seed)
        c = analysis.compare_tables(da, pa, db, pb, day, a.n_boot, a.seed)
        out["protocols"][proto] = c
        d = c["b_minus_a"]["r2"]
        print("  %-16s common rows %6d  R2 %s %.3f -> %s %.3f  (diff %+.3f, 95%% %+.3f to %+.3f)" % (
            proto, c["common_rows"], a.a, d["b"], a.b, d["a"], d["diff"], *d["ci95"]))
    out["meta"] = _stamp("compare")
    out["meta"]["predictions"] = "read from the prediction cache, which `cli run` on each table fills"
    p = analysis.write_json(out, "compare_%s_vs_%s_%s.json" % (a.a, a.b, a.model))
    print("wrote", os.path.relpath(p, C.ROOT))


def cmd_figures(a):
    from . import figures
    for p in figures.make_all(a.results, a.dataset, a.model):
        print("wrote", os.path.relpath(p, C.ROOT))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m pipeline.validation.cli", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="score models and reference methods under protocols")
    r.add_argument("--dataset", default="v4", choices=datasets.NAMES)
    r.add_argument("--models", nargs="+", default=["rf80"])
    r.add_argument("--protocols", nargs="+", default=["curve"])
    r.add_argument("--out", required=True)
    r.add_argument("--reference", help="method the others are compared against (default: first model)")
    r.add_argument("--monitors", help="EPA monitor truth parquet for the monitors-only reference")
    r.add_argument("--no-monitors", action="store_true")
    r.add_argument("--no-kriging", action="store_true")
    r.add_argument("--no-cache", action="store_true")
    r.add_argument("--no-leak-checks", action="store_true")
    r.add_argument("--n-boot", type=int, default=C.N_BOOT)
    r.add_argument("--seed", type=int, default=0)
    r.set_defaults(fn=cmd_run)
    for name, fn in (("correlation", cmd_correlation), ("population", cmd_population)):
        s = sub.add_parser(name)
        s.add_argument("--dataset", default="v4", choices=datasets.NAMES)
        if name == "correlation":
            s.add_argument("--max-pm", type=float, help="leave out readings above this (default: use all)")
        s.set_defaults(fn=fn)
    sd = sub.add_parser("seeds", help="spread of the distance curve over block partitions (one results file per seed)")
    sd.add_argument("--results", nargs="+", required=True)
    sd.add_argument("--methods", nargs="+", default=["rf80", "baseline:kriging", "baseline:idw"])
    sd.set_defaults(fn=cmd_seeds)
    w = sub.add_parser("weighted", help="population-weighted reading of the distance curve")
    w.add_argument("--results", required=True)
    w.add_argument("--dataset", default="v4", choices=datasets.NAMES)
    w.add_argument("--methods", nargs="*")
    w.add_argument("--n-boot", type=int, default=C.N_BOOT)
    w.add_argument("--seed", type=int, default=0)
    w.set_defaults(fn=cmd_weighted)
    m = sub.add_parser("monitors", help="score at EPA monitors that never entered training")
    m.add_argument("--dataset", default="v4", choices=datasets.NAMES)
    m.add_argument("--models", nargs="+", default=["rf80"])
    m.add_argument("--out", required=True)
    m.add_argument("--buffers", nargs="+", type=float, default=[0, 25, 50])
    m.add_argument("--reference")
    m.add_argument("--pool", default="all", choices=["all", "screened"])
    m.add_argument("--all-years", action="store_true", help="train on every year (place is new, time is not)")
    m.add_argument("--no-kriging", action="store_true")
    m.add_argument("--n-boot", type=int, default=C.N_BOOT)
    m.add_argument("--seed", type=int, default=0)
    m.set_defaults(fn=cmd_monitors)
    c = sub.add_parser("compare", help="two tables on the sensor-days they share (run both first)")
    c.add_argument("--a", required=True, choices=datasets.NAMES)
    c.add_argument("--b", required=True, choices=datasets.NAMES)
    c.add_argument("--model", default="rf80")
    c.add_argument("--protocols", nargs="+", default=["loso10", "block_b25", "block_b50", "block_b100", "year"])
    c.add_argument("--n-boot", type=int, default=C.N_BOOT)
    c.add_argument("--seed", type=int, default=0)
    c.set_defaults(fn=cmd_compare)
    f = sub.add_parser("figures")
    f.add_argument("--results", required=True)
    f.add_argument("--dataset", default="v4", choices=datasets.NAMES)
    f.add_argument("--model", help="model to draw (default: the reference model of the results file)")
    f.set_defaults(fn=cmd_figures)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
