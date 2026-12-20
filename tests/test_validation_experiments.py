"""The experiment runner of the validation harness (pipeline/validation/experiments.py):
the registered decision rule, the pairing against the reference, the choice of
the model to ship. Everything runs on SYNTHETIC tables built here."""
import json
import os

import numpy as np
import pandas as pd
import pytest

from pipeline.validation import config as C, experiments as X, models, monitors, run
from pipeline.validation.data import Dataset

FEATS = ["temperature", "latitude", "longitude", "dist_to_nearest_sensor", *C.NEIGHBOR_FEATURES, "month"]
START = pd.Timestamp("2024-06-01")


def synthetic(n_sensors=45, n_days=520, seed=0):
    """SYNTHETIC sensors: a shared daily level, a gradient, and a fixed offset
    per sensor that no neighbour can reveal. st_x is that offset (a static
    input that really helps); st_noise is unrelated to anything."""
    rng = np.random.default_rng(seed)
    lat, lon = rng.uniform(30.0, 33.0, n_sensors), rng.uniform(-99.0, -95.0, n_sensors)
    offset = rng.normal(0, 2.0, n_sensors)
    level = 9 + 3 * np.sin(np.arange(n_days) / 9.0) + rng.normal(0, 1.2, n_days)
    rows = []
    for s in range(n_sensors):
        for d in np.where(rng.random(n_days) > 0.12)[0]:
            pm = max(0.1, level[d] + 0.8 * (lat[s] - 31) + offset[s] + rng.normal(0, 0.8))
            rows.append((3000 + s, START + pd.Timedelta(days=int(d)), pm, lat[s], lon[s], offset[s]))
    df = pd.DataFrame(rows, columns=["sensor_id", "date", "pm25", "latitude", "longitude", "st_x"])
    df["in_tx"] = True
    df["temperature"] = 20 + rng.normal(0, 5, len(df))
    df["month"] = df["date"].dt.month
    df["st_noise"] = rng.normal(0, 1, n_sensors)[df["sensor_id"].to_numpy() - 3000]
    for c, v in (("humidity", 50.0), ("pressure", 1000.0), ("wind_speed", 3.0), ("precipitation", 0.0)):
        df[c] = v
    # SYNTHETIC monitors on a lower scale, with their own offsets
    mlat, mlon = rng.uniform(30.3, 32.7, 12), rng.uniform(-98.5, -95.5, 12)
    moff = rng.normal(0, 2.0, 12)
    t = []
    for m in range(12):
        for d in np.where(rng.random(n_days) > 0.05)[0]:
            v = 0.55 * (level[d] + 0.8 * (mlat[m] - 31) + moff[m]) + rng.normal(0, 0.3)
            t.append(("M%02d" % m, START + pd.Timedelta(days=int(d)), v, mlat[m], mlon[m], "Texas"))
    truth = pd.DataFrame(t, columns=["site_id", "date", "truth", "lat", "lon", "state"])
    site = pd.DataFrame({"st_x": moff, "st_noise": rng.normal(0, 1, 12)}, index=["M%02d" % m for m in range(12)])
    return df, truth, site


# ── the registered rule ──────────────────────────────────────────────────────
def _sensors(lo):
    return {"block_b50": {"minus_reference": {"r2": {"diff": 0.01, "ci95": [lo, 0.02]}}}}


def _monitors(d0, d50):
    return {b: {"rescaled": {"minus_reference": {"mae": {"diff": d}}}} for b, d in (("0", d0), ("50", d50))}


def test_a_group_is_kept_only_when_the_gain_is_clear_and_the_monitors_do_not_get_worse():
    assert X.decide(_sensors(0.001), _monitors(-0.01, 0.0))["kept"]
    assert not X.decide(_sensors(-0.001), _monitors(-0.01, -0.01))["kept"]      # the interval reaches zero
    assert not X.decide(_sensors(0.0), _monitors(-0.01, -0.01))["kept"]         # touching zero is not above it
    assert not X.decide(_sensors(0.001), _monitors(0.01, -0.01))["kept"]        # worse with every sensor available
    assert not X.decide(_sensors(0.001), _monitors(-0.01, 0.002))["kept"]       # worse with 50 km removed
    assert not X.decide(_sensors(0.001), {})["kept"]                            # no monitor result is not a pass
    assert not X.decide(_sensors(float("nan")), _monitors(-1, -1))["kept"]


def test_the_registered_list_respects_the_cap_and_keeps_demographics_out():
    names = [c[0] for c in X.PHASE4]
    assert len(names) == len(set(names)) and names[0] == "reference"
    assert len(X.PHASE4) + len(X.PHASE4_NOT_RUN) <= 12
    assert list(X.PHASE4[0][1]) == list(C.FEATURES)
    for _, feats, _, _ in X.PHASE4:
        assert not set(feats) & C.FORBIDDEN_FEATURES
        assert len(feats) == len(set(feats))


# ── pairing against the reference ────────────────────────────────────────────
def test_a_helpful_input_shows_a_paired_gain_and_a_useless_one_does_not(monkeypatch, tmp_path):
    monkeypatch.setattr(C, "PRED_CACHE", str(tmp_path))
    df, _, _ = synthetic()
    ref = Dataset(df, "syn_ref", features=FEATS, apply_qc=False)
    good = Dataset(df, "syn_good", features=FEATS + ["st_x"], apply_qc=False)
    noise = Dataset(df, "syn_noise", features=FEATS + ["st_noise"], apply_qc=False)
    g = X.compare_on_sensors(ref, "rf80", good, "rf80", "block_b25", n_boot=200)
    n = X.compare_on_sensors(ref, "rf80", noise, "rf80", "block_b25", n_boot=200)
    assert g["rows"] == n["rows"] == ref.n
    assert g["minus_reference"]["r2"]["ci95"][0] > 0                       # a real gain is seen
    assert g["folds_with_lower_rmse_than_reference"] >= 0.7 * g["folds_compared"]
    assert abs(n["minus_reference"]["r2"]["diff"]) < 0.25 * g["minus_reference"]["r2"]["diff"]
    # the reference block is the same whichever configuration it is compared with
    assert g["reference_scores"]["r2"] == pytest.approx(n["reference_scores"]["r2"], abs=1e-12)
    # the paired difference is the difference of the two scores on the same rows
    d = g["minus_reference"]["r2"]
    assert d["diff"] == pytest.approx(g["scores"]["r2"] - g["reference_scores"]["r2"], abs=1e-12)


def test_a_table_with_other_rows_cannot_be_paired(monkeypatch, tmp_path):
    monkeypatch.setattr(C, "PRED_CACHE", str(tmp_path))
    df, _, _ = synthetic(n_days=120)
    ref = Dataset(df, "syn_ref", features=FEATS, apply_qc=False)
    other = Dataset(df.iloc[:-7], "syn_other", features=FEATS, apply_qc=False)
    with pytest.raises(RuntimeError, match="same rows"):
        X.compare_on_sensors(ref, "rf80", other, "rf80", "block_b25", n_boot=0)


# ── the whole Phase 4 run on synthetic data ──────────────────────────────────
def test_phase4_run_writes_every_configuration_with_its_decision(monkeypatch, tmp_path):
    df, truth, site = synthetic()
    truth_path = str(tmp_path / "truth.parquet")
    truth.to_parquet(truth_path)
    monkeypatch.setattr(C, "PRED_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(C, "RESULTS", str(tmp_path / "results"))
    monkeypatch.setattr(monitors, "TRUTH", truth_path)
    monkeypatch.setattr(monitors, "HMS_MON", str(tmp_path / "none.parquet"))
    monkeypatch.setattr(monitors, "AQ", str(tmp_path / "none.parquet"))
    monkeypatch.setattr(X, "frame_with_extras", lambda ej=False: df)
    monkeypatch.setattr(X, "monitor_statics", lambda: site)
    monkeypatch.setattr(X, "_dataset", lambda frame, name, feats, allow=(): Dataset(
        frame, "syn" if list(feats) == FEATS else "syn@" + name, features=feats, apply_qc=False))
    monkeypatch.setattr(X, "PHASE4", [("reference", FEATS, "", "SYNTHETIC reference"),
                                      ("helpful", FEATS + ["st_x"], "", "SYNTHETIC input that helps"),
                                      ("useless", FEATS + ["st_noise"], "", "SYNTHETIC input that does not"),
                                      ("residual_target", FEATS, "+resid", "SYNTHETIC residual target")])
    doc, path = X.run_phase4("rf80", n_boot=200, verbose=False, out="p4.json")
    saved = json.load(open(path))
    assert set(saved["configurations"]) == {"reference", "helpful", "useless", "residual_target"}
    assert saved["rule"] == X.RULE and saved["model"] == "rf80"
    for name in ("helpful", "useless", "residual_target"):
        blk = saved["configurations"][name]
        assert set(blk["sensors"]) == {"block_b25", "block_b50"}
        assert set(blk["epa_monitors"]) == {"0", "25", "50"}
        assert blk["decision"] == X.decide(blk["sensors"], blk["epa_monitors"])
        for b in ("0", "50"):
            m = blk["epa_monitors"][b]["rescaled"]
            assert m["scores"]["n_rows"] == m["reference_scores"]["n_rows"] > 0
    h, u = saved["configurations"]["helpful"], saved["configurations"]["useless"]
    assert h["added"] == ["st_x"] and h["removed"] == []
    assert h["sensors"]["block_b50"]["minus_reference"]["r2"]["ci95"][0] > 0
    assert h["decision"]["primary_gain_interval_above_zero"]
    assert not u["decision"]["kept"]
    assert saved["configurations"]["residual_target"]["model"] == "rf80+resid"
    # re-running other block layouts records one gain per layout and can only take "kept" away
    kept_before = h["decision"]["kept"]
    doc2, _ = X.run_layouts("rf80", ["helpful"], seeds=(1, 2), n_boot=100, out="p4.json", verbose=False)
    h2 = doc2["configurations"]["helpful"]
    assert set(h2["other_block_layouts"]) == {"1", "2"}
    assert h2["decision"]["kept"] in (False, kept_before)
    assert h2["decision"]["kept"] == (kept_before and h2["decision"]["gain_positive_on_every_other_layout"])


# ── which model to ship ──────────────────────────────────────────────────────
def test_the_simplest_model_within_noise_of_the_best_is_chosen(monkeypatch, tmp_path):
    monkeypatch.setattr(C, "PRED_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(C, "RESULTS", str(tmp_path / "results"))
    df, _, _ = synthetic(n_days=200)
    ds = Dataset(df, "syn_models", features=FEATS, apply_qc=False)
    monkeypatch.setattr(X.datasets, "get", lambda name: ds)
    run.run_protocol(ds, "block_b50", ["rf80", "rf300"], with_kriging=False, n_boot=0, verbose=False)
    out, path = X.choose_model()
    assert out["chosen"] == "rf80"                       # 80 trees are as good as 300 here, and simpler
    assert out["candidates_missing"] == ["lgbm_l2", "lgbm", "xgb_l2", "xgb", "cat", "blend4"]
    t = out["block_b50"]["candidates"]
    assert t["rf80"]["within_noise_of_best"] and t["rf300"]["within_noise_of_best"]
    assert json.load(open(path))["chosen"] == "rf80"
    # a clearly worse "simplest" model is passed over
    monkeypatch.setitem(models.SPECS, "rf80", lambda: models.RF(1))
    run.run_protocol(ds, "block_b50", ["rf80", "rf300"], with_kriging=False, n_boot=0, verbose=False)
    out, _ = X.choose_model()
    assert out["block_b50"]["best"] == "rf300" and out["chosen"] == "rf300"
    assert not out["block_b50"]["candidates"]["rf80"]["within_noise_of_best"]
