"""Phase 8: should a candidate bundle replace the deployed one?

Reads results other scripts wrote and adds the paired comparisons. It trains
nothing and never touches models/.

    python -m pipeline.validation.promotion_check [--candidates rf80_v4 rf80_idw_v4]

Before it, for each candidate: build the bundle, run the calibration backtest
with it (pipeline/calibration_backtest/README.md, step 3 with --bundle), and
score the deployed recipe under the distance protocols:

    python pipeline/03_train_enhanced.py --out-dir models_candidate/rf80_v4 \\
        --table pipeline/training_table_v4.parquet --models rf --rf-trees 80 --skip-loso
    python pipeline/03_train_enhanced.py --out-dir models_candidate/rf80_idw_v4 \\
        --table pipeline/training_table_v4.parquet --models rf --rf-trees 80 --skip-loso --with-idw
    python -m pipeline.validation.cli run --dataset production --models blend4_deployed \\
        --protocols block_b25 block_b50 --out promotion_current_model --no-monitors --no-kriging

The criteria (prompt, Phase 8), each answered in the JSON per candidate:
  1  beats or ties the deployed model at EPA monitors in the calibration
     backtest under both protocols (P1, P2; test period 2025-01 to 2026-03)
  2  no worse at 25 and 50 km
  3  fits Render memory (512 MB)
  4  all tests pass: pytest is run separately into --tests-log, whose first
     line names the commit (tests_summary); it counts only on this commit
  5  training and live inputs come from the same sources
"Ties" means neither paired 95% interval of the MAE difference (resampling
whole monitors, resampling whole days) lies wholly above zero. "No worse" means
the upper end of the paired 95% interval of the R2 difference is at or above zero.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys

import numpy as np
import pandas as pd

from . import analysis, config as C, datasets, provenance, run
from .monitor_baseline_tuning import boot

N_BOOT = 2000
RENDER_MB = 512
DISTANCE_PROTOCOLS = ("block_b25", "block_b50")
KEY = ["site_id", "date", "protocol", "period"]

# The deployed recipe (rf300 + LightGBM, XGBoost and CatBoost stopped on the
# latest days) scored on the table it was trained on.
CURRENT = {"dataset": "production", "model": "blend4_deployed",
           "bundle": "models", "backtest": os.path.join("pipeline", "data_pull_cache", "backtest")}
# config: the Phase 4 configuration whose inputs the bundle has (None = the 30 production inputs).
CANDIDATES = {
    "rf80_v4": {"what": "forest of 80 trees on the repaired table, the 30 production inputs",
                "bundle": os.path.join("models_candidate", "rf80_v4"),
                "backtest": os.path.join("pipeline", "data_pull_cache", "backtest_rf80_v4"),
                "model": "rf80", "config": None},
    "rf80_idw_v4": {"what": "the same forest plus one input, the inverse-distance interpolation of the "
                            "usable sensors (the Phase 4 configuration kept)",
                    "bundle": os.path.join("models_candidate", "rf80_idw_v4"),
                    "backtest": os.path.join("pipeline", "data_pull_cache", "backtest_rf80_idw_v4"),
                    "model": "rf80", "config": "idw_input"},
}


def _abs(p):
    return p if os.path.isabs(p) else os.path.join(C.ROOT, p)


# ── 1: EPA monitors, calibration backtest ────────────────────────────────────
def backtest_pair(bt_prod, bt_cand, n_boot=N_BOOT, seed=0):
    """Deployed vs candidate on the same monitor-days, by the backtest's own
    scoring rows. Differences are candidate minus deployed (negative = the
    candidate is closer to the monitors)."""
    cols = KEY + ["truth", "is_tx", "scored", "model", "SHIPPED"]
    a = pd.read_parquet(os.path.join(bt_prod, "results", "shipped_preds.parquet"), columns=cols)
    b = pd.read_parquet(os.path.join(bt_cand, "results", "shipped_preds.parquet"), columns=cols)
    m = a.merge(b, on=KEY, suffixes=("_a", "_b"), validate="one_to_one")
    if not len(m) == len(a) == len(b):
        raise RuntimeError("the two backtests cover different monitor-days")
    if not (np.allclose(m["truth_a"], m["truth_b"]) and (m["is_tx_a"] == m["is_tx_b"]).all()):
        raise RuntimeError("the two backtests hold different monitor values")
    if not (m["scored_a"] == m["scored_b"]).all():
        raise RuntimeError("scoring rows differ between the two backtests")
    m = m[m["scored_a"].astype(bool)]
    vs = {}
    for proto in ("P1", "P2"):
        vs[proto] = {}
        for p in ("test", "train"):
            for scope in ("texas", "all_monitors"):     # texas: the backtest's headline table
                g = m[(m["protocol"] == proto) & (m["period"] == p)]
                if scope == "texas":
                    g = g[g["is_tx_a"].astype(bool)]
                for col, label in (("SHIPPED", "shipped"), ("model", "raw_model")):
                    t = g["truth_a"].to_numpy(float)
                    ea = np.abs(g[col + "_a"].to_numpy(float) - t)
                    eb = np.abs(g[col + "_b"].to_numpy(float) - t)
                    e = pd.DataFrame({"a": eb, "b": ea, "date": g["date"].to_numpy(),
                                      "site": g["site_id"].to_numpy()})
                    per_site = e.groupby("site")[["a", "b"]].mean()
                    vs[proto]["%s_%s_%s" % (p, scope, label)] = {
                        "mae_deployed": float(ea.mean()), "mae_candidate": float(eb.mean()),
                        "diff": float(eb.mean() - ea.mean()),
                        "ci95_resampling_monitors": boot(e, "site", n_boot, seed),
                        "ci95_resampling_days": boot(e, "date", n_boot, seed),
                        "monitor_days": int(len(e)), "monitors": int(len(per_site)),
                        "monitors_where_candidate_closer": int((per_site["a"] < per_site["b"]).sum()),
                    }
    # The backtest's own tables must come out of these rows unchanged.
    for bt, side in ((bt_prod, "mae_deployed"), (bt_cand, "mae_candidate")):
        with open(os.path.join(bt, "results", "verify_shipped.json")) as f:
            v = json.load(f)
        for scope, table in (("texas", "tables"), ("all_monitors", "tables_all_monitors")):
            for proto in ("P1", "P2"):
                for p in ("test", "train"):
                    for col, label in (("SHIPPED", "shipped"), ("M0", "raw_model")):
                        want = v[table][p][proto][col]["mae"]
                        got = vs[proto]["%s_%s_%s" % (p, scope, label)][side]
                        if abs(got - want) >= 5e-4:
                            raise RuntimeError("%s %s %s %s %s: %.4f here, %.4f in verify_shipped.json"
                                               % (bt, scope, proto, p, col, got, want))
    for proto in ("P1", "P2"):
        r = vs[proto]["test_texas_shipped"]
        # Worse only if an interval lies wholly above zero (candidate further from the monitors).
        r["ties_or_beats"] = bool(r["ci95_resampling_monitors"][0] <= 0 and r["ci95_resampling_days"][0] <= 0)
    return vs


def retuned(bt):
    """The calibration constants a 2023-2024 re-tune would pick for this model
    (the backtest's grid and rule: lowest mean of train P1 and P2), and their
    test MAE, next to the shipped constants."""
    with open(os.path.join(bt, "results", "tune_slope_model.json")) as f:
        t = pd.DataFrame(json.load(f)["rows"])
    w = t.pivot_table(index=["b0", "L", "k"], columns=["period", "protocol"], values="mae")
    w["train_mean"] = (w[("train", "P1")] + w[("train", "P2")]) / 2
    best = w["train_mean"].idxmin()

    def row(ix):
        r = w.loc[ix]
        return {"slope": float(ix[0]), "length_km": float(ix[1]), "shrink_k": float(ix[2]),
                "train_mean": float(r["train_mean"].iloc[0] if hasattr(r["train_mean"], "iloc") else r["train_mean"]),
                "test_P1": float(r[("test", "P1")]), "test_P2": float(r[("test", "P2")])}
    from backend import calibration
    shipped = (calibration.PARAMS["slope"], calibration.PARAMS["length_km"], calibration.PARAMS["shrink_k"])
    return {"retuned": row(best), "shipped_constants": row(shipped)}


# ── 2: distance protocols ────────────────────────────────────────────────────
def distance_dataset(cand):
    """The harness dataset whose inputs are the candidate bundle's."""
    if cand["config"] is None:
        return datasets.get("v4")
    from . import experiments
    table = {c[0]: c for c in experiments.PHASE4}
    _, feats, _, _ = table[cand["config"]]
    return experiments._dataset(experiments.frame_with_extras(), cand["config"], feats)


def distance_pair(ds_cand, model_cand, n_boot=C.N_BOOT, seed=0):
    """The deployed recipe trained on its own table vs the candidate on the
    repaired one, scored on the sensor-days both hold out (truth: the repaired
    table's value). b_minus_a > 0 means the candidate is better."""
    da = datasets.get(CURRENT["dataset"])
    out = {}
    for proto in DISTANCE_PROTOCOLS:
        pa = run.load_pred(da, proto, CURRENT["model"], seed)
        pb = run.load_pred(ds_cand, proto, model_cand, seed)
        if pa is None or pb is None:
            out[proto] = {"missing": [n for n, p in ((CURRENT["model"] + " on " + da.name, pa),
                                                     (model_cand + " on " + ds_cand.name, pb)) if p is None]}
            continue
        day = run.load_pred(ds_cand, proto, "baseline:day_mean", seed)
        c = analysis.compare_tables(da, pa, ds_cand, pb, day, n_boot, seed)
        c["no_worse"] = bool(c["b_minus_a"]["r2"]["ci95"][1] >= 0)
        out[proto] = c
    return out


def bundle_inputs(bundle_dir, ds, model):
    """The bundle's inputs and forest settings against the harness model's."""
    import joblib
    from . import models
    b = joblib.load(os.path.join(bundle_dir, "ensemble.joblib"))
    keys = ("n_estimators", "max_features", "max_depth", "min_samples_leaf", "random_state")
    harness = models.SPECS[model]().m.get_params()
    forest = b["models"]["rf"].get_params()
    return {"bundle_models": sorted(b["models"]), "bundle_weights": {k: float(v) for k, v in b["weights"].items()},
            "bundle_features": len(b["feature_names"]),
            "same_inputs_as_harness": sorted(b["feature_names"]) == sorted(ds.features),
            "forest_settings": {k: forest[k] for k in keys},
            "same_forest_settings_as_harness": all(forest[k] == harness[k] for k in keys),
            "training_table": b.get("training_table"), "training_table_sha256": b.get("training_table_sha256")}


# ── 3: memory ────────────────────────────────────────────────────────────────
_MEM = r"""
import json, os, resource, sys
from datetime import datetime, timezone
sys.path.insert(0, os.getcwd())
import pandas as pd
from backend import config, weather_feed
from backend import model as M
bundle, rows = sys.argv[1], sys.argv[2]
before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
missing = []
if bundle != "none":
    config.MODEL_PATH = os.path.join(bundle, "ensemble.joblib")
    M.state["bundle"] = M.load_bundle()
    feats = M.state["bundle"]["feature_names"]
    d = pd.read_parquet(rows)
    missing = [f for f in feats if f not in d.columns and f not in ("latitude", "longitude")]
    X = d[["lat", "lon"] + [f for f in feats if f in d.columns]]
    M.run_predictions_batch(X, weather_feed.weather_fallback(),
                            M.get_temporal(datetime(2024, 6, 15, 12, tzinfo=timezone.utc)))
peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
unit = 1 if sys.platform == "darwin" else 1024          # bytes on macOS, KiB on Linux
print(json.dumps({"peak_mb": peak * unit / 2**20, "before_load_mb": before * unit / 2**20,
                  "inputs_missing_from_rows": missing}))
"""


def _peak(bundle, rows_parquet):
    r = subprocess.run([sys.executable, "-c", _MEM, bundle, rows_parquet], cwd=C.ROOT, capture_output=True,
                       text=True, check=True)
    return json.loads(r.stdout.strip().splitlines()[-1])


def memory(bundles, n_rows):
    """Peak resident memory of a fresh process that imports the backend's model
    code, loads one bundle and predicts n_rows monitor-day rows (each bundle
    on its own backtest's rows, which carry its inputs); once with no bundle
    (the floor). Local machine, not Render."""
    out = {"rows_predicted": int(n_rows), "platform": sys.platform, "render_limit_mb": RENDER_MB}
    tmp = os.path.join(C.PIPE, "data_pull_cache", "promotion_memory_rows")
    os.makedirs(tmp, exist_ok=True)
    first = None
    for name, (bundle, bt) in bundles.items():
        rows = os.path.join(tmp, name + ".parquet")
        pd.read_parquet(os.path.join(bt, "monitor_days.parquet")).iloc[:n_rows].to_parquet(rows, index=False)
        first = first or rows
        out[name] = _peak(os.path.abspath(bundle), rows)
        out[name]["bundle_file_mb"] = os.path.getsize(os.path.join(bundle, "ensemble.joblib")) / 2**20
    out["no_bundle"] = _peak("none", first)
    return out


# ── 4: tests ─────────────────────────────────────────────────────────────────
def tests_summary(log):
    """Criterion 4, read from the pytest log: the commit and the count of
    uncommitted source files its first line records, written as
        === <when> pytest at <40-character commit> (uncommitted source files: <n>)
    and the counts on pytest's last summary line."""
    p = _abs(log)
    if not os.path.exists(p):
        return {"log": log, "found": False, "all_passed": False}
    with open(p) as f:
        text = f.read()
    head = re.search(r"^=== .*? at ([0-9a-f]{40}) \(uncommitted source files: (\d+)\)", text, re.M)
    finals = [ln for ln in text.splitlines() if re.search(r"\b\d+ (passed|failed|errors?)\b.* in [\d.]+s", ln)]
    counts = {}
    for n, k in re.findall(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?)",
                           finals[-1] if finals else ""):
        counts[{"errors": "error", "warnings": "warning"}.get(k, k)] = int(n)
    return {"log": log, "found": True, "commit": head.group(1) if head else None,
            "uncommitted_source_files": int(head.group(2)) if head else None,
            "summary_line": finals[-1].strip("= ") if finals else None, "counts": counts,
            "all_passed": bool(counts.get("passed")) and not counts.get("failed") and not counts.get("error")}


# ── 5: sources ───────────────────────────────────────────────────────────────
def live_inputs(snapshot_dir):
    """What the live server fed the model, counted over the prediction log's
    snapshots (scripts/fetch_prediction_log.py downloads them; each meta.json
    holds the server's data_sources block). Read without extracting anything."""
    import glob
    sys.path.insert(0, os.path.join(C.ROOT, "scripts"))
    from fetch_prediction_log import read_snapshot
    paths = sorted(glob.glob(os.path.join(snapshot_dir, "snapshot_*.tar.gz")))
    n = grid = live = 0
    cells, times = set(), []
    for p in paths:
        meta = json.loads(read_snapshot(p).get("meta.json") or b"{}")
        ds = meta.get("data_sources") or {}
        n += 1
        times.append(meta.get("generated_at"))
        c = ds.get("weather_grid_cells")
        if c:
            grid += 1
            cells.add(int(c))
        live += bool(ds.get("using_live_neighbors"))
    times = sorted(t for t in times if t)
    return {"snapshots": n, "first": times[0] if times else None, "last": times[-1] if times else None,
            "with_the_weather_grid_applied": grid, "weather_grid_cells_seen": sorted(cells),
            "with_live_purpleair_neighbours": live,
            "not_logged": "whether the CAMS aerosol grid was applied (the snapshots do not record it)"}


def sources(snapshot_dir=None):
    """Where the time-varying inputs come from in training (counted from the
    tables), in serving (from the server's code) and in the live server's
    own log (counted from its snapshots)."""
    v4 = pd.read_parquet(os.path.join(C.PIPE, "training_table_v4.parquet"), columns=["weather_source"])
    prod = pd.read_parquet(os.path.join(C.ROOT, "8-8-26 huge retrain", "dataset", "p2_processed_v3.parquet"),
                           columns=["weather_source"])
    out = {
        "training_weather_sources_repaired_table": {str(k): int(v) for k, v in v4["weather_source"].value_counts().items()},
        "training_weather_sources_deployed_table": {str(k): int(v) for k, v in prod["weather_source"].value_counts().items()},
        "serving_weather": "backend/predictions.py takes the model's weather inputs from "
                           "weather_feed.get_weather_grid, an Open-Meteo forecast grid of daily values "
                           "(training used Open-Meteo's archive at each sensor), and fills them with "
                           "training medians when it returns nothing",
        "serving_neighbour_inputs": "backend/purpleair.compute_neighbor_features on the live PurpleAir "
                                    "sensors, checked against the training tables' columns in "
                                    "tests/test_validation_harness.py",
    }
    if snapshot_dir:
        out["live_server_log"] = live_inputs(snapshot_dir)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--candidates", nargs="+", default=list(CANDIDATES), choices=list(CANDIDATES))
    ap.add_argument("--memory-rows", type=int, default=7000)
    ap.add_argument("--tests-log", default="docs/validation/logs/promotion_pytest.log")
    ap.add_argument("--out", default="promotion_check.json")
    ap.add_argument("--prediction-log", help="folder of prediction-log snapshot_*.tar.gz files "
                                             "(scripts/fetch_prediction_log.py --out-dir X puts them in X/snapshots)")
    a = ap.parse_args(argv)
    res = {"written_by": "python -m pipeline.validation.promotion_check", **provenance.stamp(),
           "deployed": {**CURRENT, "distance_model": "%s on %s" % (CURRENT["model"], CURRENT["dataset"])},
           "rules": {"ties_or_beats": "neither paired 95% interval of the candidate-minus-deployed MAE "
                                      "(resampling monitors, resampling days) lies wholly above zero",
                     "no_worse": "the upper end of the paired 95% interval of the candidate-minus-deployed "
                                 "R2 is at or above zero"},
           "tests": tests_summary(a.tests_log), "candidates": {}}
    t = res["tests"]
    # the tests count only if they ran on this very code, with nothing uncommitted
    t["ran_on_this_commit"] = bool(t.get("commit") == res["git_commit_at_run"]
                                   and t.get("uncommitted_source_files") == 0
                                   and res["uncommitted_source_files_at_run"] == 0)
    print("tests: %s (%s)" % (t.get("summary_line"), "this commit" if t["ran_on_this_commit"] else "NOT this commit"),
          flush=True)
    bt_prod = _abs(CURRENT["backtest"])
    res["calibration_retune_deployed"] = retuned(bt_prod)
    bundles = {"deployed": (_abs(CURRENT["bundle"]), bt_prod)}
    for name in a.candidates:
        cand = CANDIDATES[name]
        bt = _abs(cand["backtest"])
        ds = distance_dataset(cand)
        r = {"what": cand["what"], "bundle": cand["bundle"], "backtest": cand["backtest"],
             "distance_model": "%s on %s" % (cand["model"], ds.name)}
        r["inputs"] = bundle_inputs(_abs(cand["bundle"]), ds, cand["model"])
        r["backtest_vs_deployed"] = backtest_pair(bt_prod, bt)
        for proto in ("P1", "P2"):
            x = r["backtest_vs_deployed"][proto]["test_texas_shipped"]
            print("%s backtest %s test, Texas monitors: shipped MAE deployed %.3f candidate %.3f diff %+.3f "
                  "(monitors %+.3f to %+.3f, days %+.3f to %+.3f)" % (
                      name, proto, x["mae_deployed"], x["mae_candidate"], x["diff"],
                      *x["ci95_resampling_monitors"], *x["ci95_resampling_days"]), flush=True)
        r["calibration_retune"] = retuned(bt)
        r["distance_vs_deployed"] = distance_pair(ds, cand["model"])
        for proto, c in r["distance_vs_deployed"].items():
            if "missing" in c:
                print("%s distance %s: run first: %s" % (name, proto, c["missing"]), flush=True)
                continue
            d = c["b_minus_a"]["r2"]
            print("%s distance %s: R2 deployed %.3f candidate %.3f diff %+.4f (%+.4f to %+.4f) on %d common rows"
                  % (name, proto, d["b"], d["a"], d["diff"], *d["ci95"], c["common_rows"]), flush=True)
        res["candidates"][name] = r
        bundles[name] = (_abs(cand["bundle"]), bt)
    res["memory"] = memory(bundles, a.memory_rows)
    print("memory peak MB: " + ", ".join("%s %.0f" % (k, res["memory"][k]["peak_mb"])
                                         for k in ["no_bundle"] + list(bundles)), flush=True)
    res["sources"] = sources(a.prediction_log)
    dep = res["memory"]["deployed"]["peak_mb"]
    for name, r in res["candidates"].items():
        mem = res["memory"][name]
        r["memory_minus_deployed_mb"] = mem["peak_mb"] - dep
        dist = r["distance_vs_deployed"]
        r["criteria"] = {
            "1_backtest_ties_or_beats_P1": r["backtest_vs_deployed"]["P1"]["test_texas_shipped"]["ties_or_beats"],
            "1_backtest_ties_or_beats_P2": r["backtest_vs_deployed"]["P2"]["test_texas_shipped"]["ties_or_beats"],
            "2_no_worse_25km": dist.get("block_b25", {}).get("no_worse"),
            "2_no_worse_50km": dist.get("block_b50", {}).get("no_worse"),
            "3_memory_no_larger_than_deployed": bool(mem["peak_mb"] <= dep),
            "3_memory_under_the_render_limit_here": bool(mem["peak_mb"] <= RENDER_MB),
            "4_all_tests_pass_on_this_commit": bool(t["all_passed"] and t["ran_on_this_commit"]),
            "5_one_weather_source_in_training": set(res["sources"]["training_weather_sources_repaired_table"])
                                                == {"open_meteo"},
            "5_live_server_applied_that_source_in_every_logged_snapshot": (
                None if "live_server_log" not in res["sources"] else
                bool(res["sources"]["live_server_log"]["snapshots"] > 0 and
                     res["sources"]["live_server_log"]["with_the_weather_grid_applied"]
                     == res["sources"]["live_server_log"]["snapshots"])),
        }
        # Not a criterion: the bundle is the model the distance and EPA scores describe.
        r["bundle_is_the_scored_model"] = bool(r["inputs"]["same_inputs_as_harness"]
                                               and r["inputs"]["same_forest_settings_as_harness"]
                                               and not mem["inputs_missing_from_rows"])
    p = analysis.write_json(res, a.out)
    print("wrote", os.path.relpath(p, C.ROOT))
    return res


if __name__ == "__main__":
    main()
