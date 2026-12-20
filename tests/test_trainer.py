"""pipeline/03_train_enhanced.py: early stopping on held-out SENSORS (defect
D6), and the rule that a training run can never land in models/ by accident.
The table here is SYNTHETIC and tiny; nothing touches models/."""
import importlib.util
import json
import os

import joblib
import numpy as np
import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def t3():
    spec = importlib.util.spec_from_file_location("t3_under_test", os.path.join(ROOT, "pipeline", "03_train_enhanced.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def synthetic_table(n_sensors=36, n_days=260, seed=0):
    """SYNTHETIC v4-shaped table: a shared daily level plus sensor noise."""
    rng = np.random.default_rng(seed)
    lat = rng.uniform(29.6, 32.9, n_sensors)
    lon = rng.uniform(-98.8, -95.2, n_sensors)
    days = pd.date_range("2024-01-01", periods=n_days)
    level = 8 + 3 * np.sin(np.arange(n_days) / 9.0) + rng.normal(0, 1.5, n_days)
    rows = []
    for s in range(n_sensors):
        for d in range(n_days):
            if rng.random() < 0.1:
                continue
            rows.append((5000 + s, days[d], max(0.2, level[d] + rng.normal(0, 1.2)), lat[s], lon[s]))
    df = pd.DataFrame(rows, columns=["sensor_id", "date", "pm25", "latitude", "longitude"])
    df["in_tx"] = df["sensor_id"] < 5000 + n_sensors - 4          # four neighbour-only sensors
    df["GEOID"] = "48" + (df["sensor_id"] % 1000).astype(str).str.zfill(9)
    df["temperature"] = 20 + rng.normal(0, 6, len(df))
    df["humidity"] = rng.uniform(20, 95, len(df))
    df["pressure"] = 1000 + rng.normal(0, 8, len(df))
    df["wind_speed"] = rng.uniform(1, 9, len(df))
    df["wind_gusts"] = df["wind_speed"] * 1.8
    df["precipitation"] = np.where(rng.random(len(df)) < 0.2, rng.gamma(1.5, 6, len(df)), 0.0)
    df["hms_smoke"] = (rng.random(len(df)) < 0.1).astype("int8")
    df["aod"] = rng.uniform(0.05, 0.4, len(df))
    df["cams_pm25"] = np.maximum(0.5, df["pm25"] * 0.8 + rng.normal(0, 2, len(df)))
    return df


# ── early stopping ───────────────────────────────────────────────────────────
def test_training_needs_the_sensor_of_every_row(t3):
    X, y = np.random.default_rng(0).normal(size=(400, 5)), np.arange(400.0)
    with pytest.raises(ValueError, match="held-out group of sensors"):
        t3.train_ensemble(X, y, verbose=False)
    with pytest.raises(ValueError, match="one entry per training row"):
        t3.train_ensemble(X, y, groups=np.arange(10), verbose=False)
    with pytest.raises(ValueError, match="early_stop"):
        t3.train_ensemble(X, y, groups=np.arange(400), early_stop="tail", verbose=False)


def test_the_stopping_set_is_whole_sensors_and_ignores_row_order(t3):
    rng = np.random.default_rng(1)
    groups = np.repeat(np.arange(50), 40)
    fit_idx, stop_idx = t3.holdout_sensors(groups)
    held = set(groups[stop_idx])
    assert held and not held & set(groups[fit_idx])              # no sensor on both sides
    assert len(held) == 5                                         # 10% of the sensors
    assert len(stop_idx) == 5 * 40                                # with every one of their rows
    perm = rng.permutation(len(groups))
    _, stop2 = t3.holdout_sensors(groups[perm])
    assert set(groups[perm][stop2]) == held                       # the same sensors however the rows are ordered


def test_boosters_stop_on_held_out_sensors_and_are_refitted_on_every_row(t3):
    rng = np.random.default_rng(2)
    n_s, per = 40, 60
    groups = np.repeat(np.arange(n_s), per)
    X = rng.normal(size=(n_s * per, 6))
    y = 3 * X[:, 0] + np.sin(X[:, 1]) + rng.normal(0, 0.5, len(X))
    info = {}
    models = t3.train_ensemble(X, y, groups=groups, verbose=False, which=["lgbm", "xgb"], info=info)
    assert set(models) == {"lgbm", "xgb"}
    for name in ("lgbm", "xgb"):
        assert info[name]["early_stop"] == "sensors" and info[name]["refit_on_all_rows"] is True
        assert 1 <= info[name]["trees"] <= t3.MAX_ROUNDS
    assert models["lgbm"].n_estimators == info["lgbm"]["trees"]   # refitted with exactly that many trees
    assert models["lgbm"].n_features_in_ == 6 and models["lgbm"].booster_.num_trees() == info["lgbm"]["trees"]
    assert models["xgb"].get_booster().num_boosted_rounds() == info["xgb"]["trees"]
    # squared error is a named option; the default stays the production Huber loss
    l2 = t3.train_ensemble(X, y, groups=groups, verbose=False, which=["lgbm"], loss="l2")
    assert l2["lgbm"].objective == "regression" and models["lgbm"].objective == "huber"


def test_the_old_row_order_stopping_must_be_asked_for_by_name(t3):
    rng = np.random.default_rng(3)
    X = rng.normal(size=(1500, 4))
    y = X[:, 0] + rng.normal(0, 0.3, 1500)
    info = {}
    m = t3.train_ensemble(X, y, verbose=False, which=["lgbm"], early_stop="last_rows", info=info)
    assert info["lgbm"]["early_stop"] == "last_rows" and info["lgbm"]["refit_on_all_rows"] is False
    assert m["lgbm"].n_estimators == t3.MAX_ROUNDS                # the old path keeps the capped model as fitted


# ── where a run may write ────────────────────────────────────────────────────
def test_a_run_cannot_write_into_models_without_the_explicit_flag(t3, tmp_path):
    with pytest.raises(SystemExit, match="refusing to write into models/"):
        t3.resolve_out_dir("models")
    with pytest.raises(SystemExit, match="refusing to write into models/"):
        t3.resolve_out_dir(os.path.join(ROOT, "models", ""))
    assert t3.resolve_out_dir(str(tmp_path / "cand")) == str(tmp_path / "cand")
    with pytest.raises(SystemExit):                               # --out-dir is required
        t3.parse_args([])


def test_end_to_end_run_writes_only_into_the_output_directory(t3, tmp_path):
    table = tmp_path / "table.parquet"
    synthetic_table().to_parquet(table, index=False)
    deployed = os.path.join(ROOT, "models", "ensemble.joblib")
    before = (os.path.getmtime(deployed), os.path.getsize(deployed))
    out = tmp_path / "candidate"
    t3.main(["--out-dir", str(out), "--table", str(table), "--models", "rf", "lgbm", "--skip-loso"])
    assert (os.path.getmtime(deployed), os.path.getsize(deployed)) == before      # models/ untouched
    assert sorted(os.listdir(out)) == ["ensemble.joblib", "feature_names.json", "metrics.json",
                                       "sensor_recent_pm.json"]
    b = joblib.load(out / "ensemble.joblib")
    assert set(b["models"]) == {"rf", "lgbm"} and b["feature_names"] == t3.FEATURES
    assert b["fit_info"]["lgbm"]["early_stop"] == "sensors" and b["fit_info"]["lgbm"]["refit_on_all_rows"]
    assert b["models"]["lgbm"].n_estimators == b["fit_info"]["lgbm"]["trees"]
    assert b["training_table"].endswith("table.parquet") and len(b["training_table_sha256"]) == 64
    assert b["training_sensors"] == 32                              # the four neighbour-only sensors are not targets
    assert set(b["feature_fill"]) >= set(t3.FEATURES) - {"hms_smoke"}
    with open(out / "metrics.json") as f:
        m = json.load(f)
    assert "held-out sensors" in m["early_stopping"] and "loso_cv" not in m
    single = tmp_path / "rf_only"
    t3.main(["--out-dir", str(single), "--table", str(table), "--models", "rf", "--skip-loso"])
    b1 = joblib.load(single / "ensemble.joblib")
    assert b1["weights"] == {"rf": 1.0} and b1["weights_source"] == "single_model"
    assert b1["version"] == "candidate_rf_huber"


def test_the_forest_size_can_be_chosen_and_is_named_in_the_version(t3, tmp_path):
    table = tmp_path / "table.parquet"
    synthetic_table().to_parquet(table, index=False)
    out = tmp_path / "rf80"
    t3.main(["--out-dir", str(out), "--table", str(table), "--models", "rf", "--rf-trees", "80", "--skip-loso"])
    b = joblib.load(out / "ensemble.joblib")
    assert len(b["models"]["rf"].estimators_) == 80 and b["fit_info"]["rf"]["trees"] == 80
    assert b["version"] == "candidate_rf_huber_rf80"
    assert t3.parse_args(["--out-dir", "x"]).rf_trees == 300          # production default unchanged


def test_with_idw_adds_the_input_and_needs_skip_loso(t3, tmp_path):
    table = tmp_path / "table.parquet"
    synthetic_table().to_parquet(table, index=False)
    with pytest.raises(SystemExit, match="skip-loso"):
        t3.main(["--out-dir", str(tmp_path / "x"), "--table", str(table), "--models", "rf", "--with-idw"])
    out = tmp_path / "idw"
    t3.main(["--out-dir", str(out), "--table", str(table), "--models", "rf", "--rf-trees", "20",
             "--with-idw", "--skip-loso"])
    b = joblib.load(out / "ensemble.joblib")
    assert b["feature_names"] == t3.FEATURES + ["idw_pm25"] and "idw_pm25" not in t3.FEATURES
    assert b["models"]["rf"].n_features_in_ == len(t3.FEATURES) + 1
    assert b["version"] == "candidate_rf_huber_rf20_idw" and "idw_pm25" in b["feature_fill"]
