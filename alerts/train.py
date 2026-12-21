"""Train the forecast model (spec 1.4 and 1.7).

    python -m alerts.train

LightGBM binary classifier for "orange (NowCast >= 35.5) at some hour in the
next 3 hours", with scale_pos_weight = negatives / positives, early stopping on
validation average precision, and a small grid (num_leaves 15, 31, 63;
learning_rate 0.03, 0.05; min_child_samples 20, 50) of which the best on
validation is kept. Isotonic regression fit on the validation predictions
calibrates it; the alert threshold maximises F2 on validation.

Rows used: training-period rows of training sensors (not held out) to fit;
validation-period rows of training sensors to stop early, choose the grid
point, calibrate and pick the threshold. Rows whose 3-hour label window
crosses into the next split are never used (embargo).

Level 2 (NowCast >= 55.5) gets its own model only if the training data holds at
least 50 level-2 events; otherwise level 2 uses the sensor-first rule only.

Optional: a LightGBM regressor of the max NowCast over the next 3 hours
(spec 1.8, method 5).

Writes alerts/models/forecast_v1.txt (booster.save_model), forecast_v1_calibrator.joblib,
forecast_v1_meta.json (threshold, features, chosen parameters), the training
curve alerts/eval/training_curve.png and alerts/eval/training.json.
"""
from __future__ import annotations

import itertools
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from . import config as C
from .features import FEATURES

GRID = {"num_leaves": (15, 31, 63), "learning_rate": (0.03, 0.05), "min_child_samples": (20, 50)}
MAX_ROUNDS = 3000
EARLY_STOP = 100
BASE_PARAMS = {"objective": "binary", "metric": "average_precision", "verbosity": -1, "seed": C.SEED,
               "deterministic": True, "force_row_wise": True, "num_threads": 8,
               "feature_fraction": 0.9, "bagging_fraction": 0.9, "bagging_freq": 1}


def fit_rows(table: pd.DataFrame, split: str, label: str = "y1") -> pd.DataFrame:
    m = (table["split"] == split) & ~table["held_out"] & ~table["embargo"] & table[label].notna()
    return table.loc[m]


def f2_best_threshold(prob: np.ndarray, y: np.ndarray) -> dict:
    """The probability threshold (alert when prob >= threshold) with the highest
    F2 = 5PR / (4P + R) on these rows."""
    prob = np.asarray(prob, dtype=float)
    y = np.asarray(y, dtype=int)
    order = np.argsort(-prob, kind="mergesort")
    p_sorted, y_sorted = prob[order], y[order]
    tp = np.cumsum(y_sorted)
    k = np.arange(1, len(y_sorted) + 1)
    last = np.r_[p_sorted[1:] != p_sorted[:-1], True]     # end of each block of equal probabilities
    tp, k, thr = tp[last], k[last], p_sorted[last]
    pos = y.sum()
    precision = tp / k
    recall = tp / pos if pos else np.zeros_like(tp, dtype=float)
    with np.errstate(invalid="ignore", divide="ignore"):
        f2 = np.where(4 * precision + recall > 0, 5 * precision * recall / (4 * precision + recall), 0.0)
    i = int(np.argmax(f2))
    return {"threshold": float(thr[i]), "f2": float(f2[i]), "precision": float(precision[i]),
            "recall": float(recall[i]), "alerts_share": float(k[i] / len(y))}


def _train_one(params, dtrain, dval):
    import lightgbm as lgb
    rec = {}
    booster = lgb.train(params, dtrain, num_boost_round=MAX_ROUNDS, valid_sets=[dval], valid_names=["validation"],
                        callbacks=[lgb.early_stopping(EARLY_STOP, first_metric_only=True, verbose=False),
                                   lgb.record_evaluation(rec)])
    return booster, rec["validation"][params["metric"]]


def train_classifier(train: pd.DataFrame, val: pd.DataFrame, label: str, grid: dict = GRID) -> dict:
    import lightgbm as lgb
    from sklearn.isotonic import IsotonicRegression
    from sklearn.metrics import average_precision_score, brier_score_loss

    pos = int((train[label] == 1).sum())
    neg = int((train[label] == 0).sum())
    spw = neg / pos
    X, y = train[list(FEATURES)], train[label].astype(int)
    Xv, yv = val[list(FEATURES)], val[label].astype(int)
    dtrain = lgb.Dataset(X, y, free_raw_data=False)
    dval = lgb.Dataset(Xv, yv, reference=dtrain, free_raw_data=False)
    results = []
    best = None
    for nl, lr, mcs in itertools.product(grid["num_leaves"], grid["learning_rate"], grid["min_child_samples"]):
        params = {**BASE_PARAMS, "num_leaves": nl, "learning_rate": lr, "min_child_samples": mcs,
                  "scale_pos_weight": spw}
        booster, curve = _train_one(params, dtrain, dval)
        ap = float(max(curve))
        row = {"num_leaves": nl, "learning_rate": lr, "min_child_samples": mcs,
               "best_iteration": int(booster.best_iteration), "validation_ap": ap}
        results.append(row)
        print(f"    leaves {nl:>2} lr {lr} min_child {mcs}: AP {ap:.4f} at round {booster.best_iteration}", flush=True)
        if best is None or ap > best["row"]["validation_ap"]:
            best = {"row": row, "booster": booster, "curve": curve, "params": params}
    booster = best["booster"]
    raw_val = booster.predict(Xv, num_iteration=booster.best_iteration)
    iso = IsotonicRegression(y_min=0.0, y_max=1.0, out_of_bounds="clip").fit(raw_val, yv)
    cal_val = iso.predict(raw_val)
    thr = f2_best_threshold(cal_val, yv.to_numpy())
    return {
        "booster": booster, "calibrator": iso, "curve": best["curve"], "params": best["params"],
        "grid": results, "chosen": best["row"], "threshold": thr,
        "train_rows": len(train), "train_positives": pos, "train_negatives": neg, "scale_pos_weight": spw,
        "validation_rows": len(val), "validation_positives": int(yv.sum()),
        "validation_ap_raw": float(average_precision_score(yv, raw_val)),
        "validation_ap_calibrated": float(average_precision_score(yv, cal_val)),
        "validation_brier_calibrated": float(brier_score_loss(yv, cal_val)),
    }


def train_regressor(train: pd.DataFrame, val: pd.DataFrame, chosen: dict) -> dict:
    import lightgbm as lgb
    tr = train[train["max3"].notna()]
    va = val[val["max3"].notna()]
    params = {**BASE_PARAMS, "objective": "regression", "metric": "l2", "num_leaves": chosen["num_leaves"],
              "learning_rate": chosen["learning_rate"], "min_child_samples": chosen["min_child_samples"]}
    dtrain = lgb.Dataset(tr[list(FEATURES)], tr["max3"], free_raw_data=False)
    dval = lgb.Dataset(va[list(FEATURES)], va["max3"], reference=dtrain, free_raw_data=False)
    booster, curve = _train_one(params, dtrain, dval)
    return {"booster": booster, "best_iteration": int(booster.best_iteration),
            "validation_rmse": float(np.sqrt(min(curve)))}


def plot_curve(curve, chosen: dict, path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(8, 4.5), dpi=150)
    ax.plot(np.arange(1, len(curve) + 1), curve, color="#2b6cb0", lw=2)
    bi = chosen["best_iteration"]
    ax.axvline(bi, color="#c05621", ls="--", lw=1.5)
    ax.annotate(f"kept: round {bi}", (bi, curve[bi - 1]), textcoords="offset points", xytext=(8, -18), fontsize=11)
    ax.set_xlabel("Boosting round", fontsize=12)
    ax.set_ylabel("Validation average precision", fontsize=12)
    ax.set_title("Forecast model: validation average precision per round", fontsize=13)
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def level2_events_in_training() -> int:
    s = json.loads((C.EVAL / "dataset_summary.json").read_text())
    return int(s["splits"]["train"]["level2_events_training_sensors"])


def run(table: pd.DataFrame, models_dir: Path = C.MODELS, eval_dir: Path = C.EVAL, grid: dict = GRID,
        level2_events: int | None = None, with_regressor: bool = True) -> dict:
    import joblib
    models_dir.mkdir(parents=True, exist_ok=True)
    eval_dir.mkdir(parents=True, exist_ok=True)
    out = {"written_by": "python -m alerts.train",
           "written_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "features": list(FEATURES), "grid": grid}
    train, val = fit_rows(table, "train"), fit_rows(table, "validation")
    print(f"  level 1: {len(train):,} training rows ({int(train['y1'].sum()):,} positive), "
          f"{len(val):,} validation rows ({int(val['y1'].sum()):,} positive)", flush=True)
    r = train_classifier(train, val, "y1", grid)
    r["booster"].save_model(str(models_dir / "forecast_v1.txt"), num_iteration=r["booster"].best_iteration)
    joblib.dump(r["calibrator"], models_dir / "forecast_v1_calibrator.joblib")
    meta = {"model": "forecast_v1", "label": "max(NowCast at t+1..t+3) >= 35.5",
            "features": list(FEATURES), "threshold": r["threshold"]["threshold"],
            "params": {k: v for k, v in r["params"].items()}, "best_iteration": r["chosen"]["best_iteration"],
            "calibrator": "isotonic regression on validation predictions (forecast_v1_calibrator.joblib)",
            "calibrator_points": {"x": [float(v) for v in r["calibrator"].X_thresholds_],
                                  "y": [float(v) for v in r["calibrator"].y_thresholds_]}}
    (models_dir / "forecast_v1_meta.json").write_text(json.dumps(meta, indent=1) + "\n")
    (models_dir / "forecast_v1_features.json").write_text(json.dumps(list(FEATURES), indent=1) + "\n")
    plot_curve(r["curve"], r["chosen"], eval_dir / "training_curve.png")
    out["level1"] = {k: v for k, v in r.items() if k not in ("booster", "calibrator", "curve")}
    out["level1"]["validation_curve_ap"] = [float(v) for v in r["curve"]]

    n2 = level2_events if level2_events is not None else level2_events_in_training()
    out["level2"] = {"training_events": n2, "min_events": C.LEVEL2_MIN_EVENTS}
    if n2 >= C.LEVEL2_MIN_EVENTS:
        train2, val2 = fit_rows(table, "train", "y2"), fit_rows(table, "validation", "y2")
        r2 = train_classifier(train2, val2, "y2", grid)
        r2["booster"].save_model(str(models_dir / "forecast_v1_level2.txt"), num_iteration=r2["booster"].best_iteration)
        joblib.dump(r2["calibrator"], models_dir / "forecast_v1_level2_calibrator.joblib")
        out["level2"].update({"decision": "second model trained",
                              **{k: v for k, v in r2.items() if k not in ("booster", "calibrator", "curve")}})
    else:
        out["level2"]["decision"] = (f"sensor-first rule only (fewer than {C.LEVEL2_MIN_EVENTS} level-2 events "
                                     f"in the training data)")
        for name in ("forecast_v1_level2.txt", "forecast_v1_level2_calibrator.joblib"):
            (models_dir / name).unlink(missing_ok=True)     # an earlier run's level-2 model must not linger

    if with_regressor:
        rg = train_regressor(train, val, r["chosen"])
        rg["booster"].save_model(str(models_dir / "forecast_v1_regressor.txt"), num_iteration=rg["best_iteration"])
        out["regressor"] = {k: v for k, v in rg.items() if k != "booster"}
    (eval_dir / "training.json").write_text(json.dumps(out, indent=1, default=float) + "\n")
    return out


def main():
    table = pd.read_parquet(C.DATA / "table.parquet")
    out = run(table)
    l1 = out["level1"]
    print(json.dumps({"chosen": l1["chosen"], "threshold": l1["threshold"], "level2": out["level2"].get("decision")},
                     indent=1))


if __name__ == "__main__":
    main()
