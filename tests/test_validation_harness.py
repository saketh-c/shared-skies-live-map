"""The validation harness (pipeline/validation/): its folds, its features, its
scores, and above all that it notices when a held-out reading leaks into the
model inputs. Everything here runs on small SYNTHETIC tables built in the test."""
import importlib.util
import json
import os

import numpy as np
import pandas as pd
import pytest
from sklearn.metrics import mean_absolute_error, r2_score

from pipeline.validation import analysis, audit, baselines, config as C, features, metrics, protocols, run
from pipeline.validation.data import Dataset, haversine_km as data_haversine

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SMALL = ["temperature", "latitude", "longitude", "dist_to_nearest_sensor", *C.NEIGHBOR_FEATURES, "aod"]


def test_every_block_layout_is_a_different_partition():
    ds = dataset()
    def part(seed):
        return sorted(tuple(np.where(f.test_sensors)[0]) for f in protocols.build(ds, "block_b25", seed=seed))
    layouts = [part(s) for s in range(5)]
    assert all(layouts[i] != layouts[j] for i in range(5) for j in range(i))
    tx = np.where(ds.target_ok)[0]
    labs = [protocols.block_groups(ds, seed=s)[tx] for s in range(5)]
    need = int(np.ceil(protocols.LAYOUT_MIN_MOVED * len(tx)))
    assert all(protocols.sensors_moved(labs[i], labs[j]) >= need for i in range(5) for j in range(i))
    assert protocols.sensors_moved(labs[0], labs[0][::-1][::-1]) == 0
    from sklearn.cluster import KMeans                                  # layout 0 is unchanged
    km = KMeans(C.N_BLOCKS, n_init=10, random_state=0).fit_predict(ds.xy[tx])
    assert protocols.block_layout_state(ds, seed=0)[0] == 0
    assert protocols._partition_key(protocols.block_groups(ds, seed=0)[tx]) == protocols._partition_key(km)


def synthetic(n_sensors=40, n_days=150, seed=0):
    """SYNTHETIC sensors over east Texas: a shared daily level, a north-south
    gradient and independent noise, with about 15% of days missing."""
    rng = np.random.default_rng(seed)
    lat = rng.uniform(29.5, 33.0, n_sensors)
    lon = rng.uniform(-99.0, -95.0, n_sensors)
    level = 8 + 3 * np.sin(np.arange(n_days) / 7.0) + rng.normal(0, 1.5, n_days)
    rows = []
    for s in range(n_sensors):
        for d in np.where(rng.random(n_days) > 0.15)[0]:
            pm = max(0.1, level[d] + 0.8 * (lat[s] - 31) + rng.normal(0, 1.0))
            rows.append((1000 + s, pd.Timestamp("2024-06-01") + pd.Timedelta(days=int(d)), pm, lat[s], lon[s]))
    df = pd.DataFrame(rows, columns=["sensor_id", "date", "pm25", "latitude", "longitude"])
    df["in_tx"] = True
    df["temperature"] = 20 + rng.normal(0, 5, len(df))
    df["aod"] = np.where(df["date"] < pd.Timestamp("2024-07-01"), np.nan, rng.uniform(0.05, 0.4, len(df)))
    return df


def dataset(df=None, feats=SMALL, **kw):
    kw.setdefault("apply_qc", False)
    return Dataset(synthetic() if df is None else df, "synthetic", features=feats, **kw)


# ── the feature list ─────────────────────────────────────────────────────────
def test_feature_list_is_the_production_one():
    with open(os.path.join(ROOT, "models", "feature_names.json")) as f:
        assert json.load(f) == C.FEATURES


def test_coast_points_match_the_backend():
    from backend import model as M
    assert [tuple(p) for p in M.TX_COAST_POINTS] == C.TX_COAST_POINTS


@pytest.mark.parametrize("col", ["pct_low_income", "ejf_score", "traffic_proximity", "POPULATION"])
def test_demographic_and_ejscreen_columns_are_refused(col):
    df = synthetic()
    df[col] = 1.0
    with pytest.raises(ValueError, match="never be model inputs"):
        dataset(df, SMALL + [col])


# ── neighbour features ───────────────────────────────────────────────────────
def test_neighbour_features_equal_the_production_function():
    spec = importlib.util.spec_from_file_location("nf", os.path.join(ROOT, "pipeline", "neighbor_features.py"))
    nf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(nf)
    df = synthetic(seed=3)
    want = nf.compute_neighbor_features_df(df, df, target_col="pm25")
    ds = dataset(df, cap=None)
    X, _ = features.assemble(ds, np.arange(ds.n), ds.pool_ok, 0.0)
    for c in C.NEIGHBOR_FEATURES:
        np.testing.assert_allclose(X[:, ds.features.index(c)], want[c], rtol=1e-4, atol=1e-4, err_msg=c)


def test_idw_input_is_the_same_in_the_harness_training_and_serving():
    """idw_pm25 (kept by Phase 4) has one formula in three places: the harness
    (features.block_at), training (pipeline/neighbor_features.compute_idw_df)
    and the live server (backend/purpleair.compute_neighbor_features)."""
    spec = importlib.util.spec_from_file_location("nf", os.path.join(ROOT, "pipeline", "neighbor_features.py"))
    nf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(nf)
    df = synthetic(seed=4)
    ds = dataset(df, feats=SMALL + ["idw_pm25"], cap=None)
    X, _ = features.assemble(ds, np.arange(ds.n), ds.pool_ok, 0.0)
    harness = X[:, ds.features.index("idw_pm25")]
    train = nf.compute_idw_df(df, df, target_col="pm25")
    key = pd.MultiIndex.from_arrays([df["sensor_id"].to_numpy(), pd.to_datetime(df["date"]).to_numpy()])
    order = key.get_indexer(pd.MultiIndex.from_arrays([np.asarray(ds.sensors["sensor_id"])[ds.si],
                                                       pd.to_datetime(ds.date).to_numpy()]))
    assert X.dtype == np.float32                       # the harness stores inputs as float32,
    np.testing.assert_allclose(train[order], harness, rtol=1e-6)   # so equal to float32 precision

    from backend import purpleair as pa
    rng = np.random.default_rng(1)
    qlat, qlon = rng.uniform(29.0, 33.5, 25), rng.uniform(-99.5, -94.5, 25)
    day = df["date"].min()
    pool = df[df["date"] == day]
    assert len(pool) >= pa.MIN_LIVE_SENSORS
    got = pa.compute_neighbor_features(qlat, qlon, [{"lat": a, "lon": b, "pm25": c} for a, b, c in
                                                     zip(pool["latitude"], pool["longitude"], pool["pm25"])])
    d = data_haversine(qlat[:, None], qlon[:, None], pool["latitude"].to_numpy()[None, :],
                       pool["longitude"].to_numpy()[None, :])
    w = np.where(d <= 250.0, np.maximum(d, 0.1) ** -2.0, 0.0)
    want = np.where(w.sum(1) > 0, (w @ pool["pm25"].to_numpy()) / np.where(w.sum(1) > 0, w.sum(1), 1),
                    pool["pm25"].mean())
    np.testing.assert_allclose(got["idw_pm25"], want, rtol=1e-12)
    assert pa.IDW_MAX_KM == nf.IDW_MAX_KM == 250.0 and pa.IDW_MIN_KM == nf.IDW_MIN_KM == 0.1


def test_a_buffer_is_the_same_as_deleting_the_near_sensors():
    ds = dataset()
    b = 60.0
    for s in (0, 7, 23):
        rows = np.where(ds.si == s)[0]
        with_buffer, _ = features.assemble(ds, rows, ds.pool_ok, b)
        far = ds.pool_ok & ~((ds.DK[s] >= 0) & (ds.DK[s] <= b))
        deleted, _ = features.assemble(ds, rows, far, 0.0)
        np.testing.assert_allclose(with_buffer, deleted, equal_nan=True)
        j = ds.features.index("dist_to_nearest_sensor")
        assert (with_buffer[:, j] > b).all()
        assert (with_buffer[:, ds.features.index("nbr_count_25km")] == 0).all()


def test_missing_values_are_filled_from_training_rows_only():
    ds = dataset()
    fold = protocols.build(ds, "block_b0")[0]
    tr, te = protocols.fold_rows(ds, fold)
    Xtr, nb = features.assemble(ds, tr, fold.train_pool, 0.0)
    Xte, _ = features.assemble(ds, te, fold.test_pool, 0.0, grand=nb["grand"])
    j = ds.features.index("aod")
    assert np.isnan(Xtr[:, j]).any() and np.isnan(Xte[:, j]).any()
    med = features.fit_fill(ds, Xtr)
    assert med[j] == pytest.approx(np.nanmedian(Xtr[:, j]))
    assert med[j] != pytest.approx(np.nanmedian(np.r_[Xtr[:, j], Xte[:, j]]), abs=1e-12)
    assert np.isfinite(features.apply_fill(Xte, med)).all()
    kept = dataset(keep_missing=["aod"])
    assert np.isnan(features.fit_fill(kept, Xtr)[j])


# ── folds ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("name,b", [("block_b0", 0), ("block_b25", 25), ("block_b100", 100), ("loso10", 0)])
def test_every_sensor_is_held_out_once_and_the_buffer_is_respected(name, b):
    ds = dataset()
    folds = protocols.build(ds, name)
    times = np.zeros(ds.S, int)
    for f in folds:
        times += f.test_sensors
        assert not (f.test_sensors & f.train_sensors).any()
        assert not (f.test_sensors & f.train_pool).any()      # held-out sensors never feed training rows
        if f.train_sensors.any() and b > 0:
            d = ds.DK[np.ix_(f.train_sensors, f.test_sensors)]
            assert d.min() > b
    assert (times[ds.target_ok] == 1).all()


def test_year_and_season_splits_separate_time():
    df = synthetic(n_days=500, seed=2)
    ds = dataset(df)
    f = protocols.build(ds, "year")[0]
    tr, te = protocols.fold_rows(ds, f)
    assert ds.year[tr].max() <= C.TRAIN_LAST_YEAR < ds.year[te].min()
    for f in protocols.build(ds, "season_out"):
        tr, te = protocols.fold_rows(ds, f)
        assert not set(ds.month[tr]) & set(ds.month[te])
    f = protocols.build(ds, "block_b25_year")[0]
    tr, te = protocols.fold_rows(ds, f)
    assert ds.year[tr].max() <= C.TRAIN_LAST_YEAR < ds.year[te].min()
    assert not set(ds.si[tr]) & set(ds.si[te])


def test_city_fold_holds_out_the_city_and_its_surroundings():
    df = synthetic(n_sensors=80, seed=5)
    ds = dataset(df)
    f = protocols.build(ds, "city_DFW_live")[0]
    lat, lon, rad = C.CITIES["DFW"]
    from pipeline.validation.data import haversine_km
    inside = haversine_km(ds.lat, ds.lon, lat, lon) <= rad
    assert (f.test_sensors == (inside & ds.target_ok)).all() and f.b == 0
    if f.test_sensors.any() and f.train_sensors.any():
        assert ds.DK[np.ix_(f.train_sensors, f.test_sensors)].min() > C.CITY_TRAIN_BUFFER_KM
    assert protocols.build(ds, "city_DFW_b100")[0].b == 100


# ── leak checks ──────────────────────────────────────────────────────────────
def test_clean_protocols_pass_the_leak_checks():
    ds = dataset(synthetic(n_days=450, seed=2))      # long enough to reach 2025 for the year split
    for name in ("loso10", "block_b25", "year", "block_b25_year", "season_out"):
        res = run.run_protocol(ds, name, ["rf80"], with_kriging=False, n_boot=0, use_cache=False, verbose=False)
        assert res["leak_checks"]["structural_ok"] and not res["leak_checks"]["tripwire_hits"]
        assert res["leak_checks"]["sensors_probed"] > 0


def test_planted_leak_own_reading_inside_the_neighbour_mean_is_caught(monkeypatch):
    """Plant: let a sensor count as its own neighbour, so its own same-day
    reading is averaged into the neighbour features of the row being scored."""
    def leaky(ds, pool, b):
        return ((ds.DK > b) if b > 0 else (ds.DK >= -1)) & pool[None, :]
    monkeypatch.setattr(features, "usable", leaky)
    ds = dataset()
    fold = protocols.build(ds, "loso10")[0]
    st = audit.structural(ds, fold)
    assert st["test_ok"] is False and "nbr_pm25_50km" in st["test_columns_moved"]
    with pytest.raises(audit.LeakError):
        run.run_protocol(ds, "loso10", ["rf80"], with_kriging=False, n_boot=0, use_cache=False, verbose=False)


def test_planted_leak_as_a_ready_made_column_is_caught():
    """Plant: a column that already holds the row's own reading (plus a little noise)."""
    df = synthetic()
    df["sneaky"] = df["pm25"] + np.random.default_rng(1).normal(0, 0.2, len(df))
    ds = dataset(df, SMALL + ["sneaky"])
    with pytest.raises(audit.LeakError):
        run.run_protocol(ds, "block_b25", ["rf80"], with_kriging=False, n_boot=0, use_cache=False, verbose=False)


def test_the_random_row_split_is_flagged_as_leaky_and_labelled():
    ds = dataset()
    res = run.run_protocol(ds, "random80_20", ["rf80"], with_kriging=False, n_boot=0, use_cache=False, verbose=False)
    assert res["leak_checks"]["structural_ok"] is False     # reported, not raised: it is the labelled leaky diagnostic


@pytest.mark.parametrize("name", ["loso10", "block_b25", "block_b100"])
def test_reference_methods_never_see_the_held_out_sensor(name):
    ds = dataset(synthetic(n_sensors=60, seed=4))
    for fold in protocols.build(ds, name)[:3]:
        assert audit.baselines_structural(ds, fold) == []


def test_a_leaky_reference_method_is_caught(monkeypatch):
    def leaky(ds, pool, b):
        return ((ds.DK > b) if b > 0 else (ds.DK >= -1)) & pool[None, :]
    monkeypatch.setattr(baselines, "usable", leaky)
    ds = dataset()
    assert set(audit.baselines_structural(ds, protocols.build(ds, "loso10")[0])) == {"nearest", "idw", "kriging"}


def test_scrambling_restores_the_data():
    ds = dataset()
    before = ds.Y.copy()
    cells = np.zeros((ds.T, ds.S), bool)
    cells[:, :5] = True
    with audit.scrambled(ds, cells):
        assert not np.allclose(ds.Y, before)
    np.testing.assert_array_equal(ds.Y, before)


# ── scores ───────────────────────────────────────────────────────────────────
def _scored(seed=0, n=3000, sites=30):
    rng = np.random.default_rng(seed)
    site = rng.integers(0, sites, n)
    y = rng.gamma(4, 2.5, n)
    p = y + rng.normal(0.4, 2.0, n) + 0.05 * site
    return y, p, site


def test_scores_agree_with_sklearn():
    y, p, site = _scored()
    s = metrics.scores(metrics.site_sums(y, p, site, np.full(len(y), y.mean())))
    assert s["r2"] == pytest.approx(r2_score(y, p))
    assert s["mae"] == pytest.approx(mean_absolute_error(y, p))
    assert s["rmse"] == pytest.approx(np.sqrt(np.mean((y - p) ** 2)))
    assert s["bias"] == pytest.approx(np.mean(p - y))
    assert s["skill_vs_day"] == pytest.approx(r2_score(y, p))      # the day mean here is the global mean
    hi = y >= 17
    assert s["recall_17"] == pytest.approx(((p >= 17) & hi).sum() / hi.sum())
    from scipy.stats import spearmanr
    g = pd.DataFrame({"y": y, "p": p, "s": site}).groupby("s").mean()
    assert s["site_rank_r"] == pytest.approx(spearmanr(g.y, g.p)[0])
    assert s["site_mean_r"] == pytest.approx(np.corrcoef(g.y, g.p)[0, 1])


def test_the_bootstrap_resamples_sites_not_rows():
    y, p, site = _scored()
    S = metrics.site_sums(y, p, site)
    W = metrics.boot_weights(None, S["n"] > 0, 200, 0)
    assert (W.sum(1) == (S["n"] > 0).sum()).all()                # each draw picks as many SITES as there are
    out = metrics.summarize(S, 200)
    lo, hi = out["ci95"]["r2"]
    assert lo < out["r2"] < hi and out["n_sites"] == 30


def test_site_bootstrap_is_wider_than_a_row_bootstrap_when_sites_differ():
    rng = np.random.default_rng(0)
    site = np.repeat(np.arange(12), 400)
    y = rng.gamma(4, 2.5, len(site))
    p = y + rng.normal(0, 1, len(site)) + rng.normal(0, 3, 12)[site]      # each site has its own offset
    lo, hi = metrics.summarize(metrics.site_sums(y, p, site), 400)["ci95"]["mae"]
    e = np.abs(p - y)
    rows = [e[rng.integers(0, len(e), len(e))].mean() for _ in range(400)]
    assert (hi - lo) > 3 * (np.percentile(rows, 97.5) - np.percentile(rows, 2.5))


def test_paired_bootstrap_sees_a_real_gain_and_ignores_noise():
    y, p, site = _scored()
    rng = np.random.default_rng(9)
    better = y + (p - y) * 0.7
    same = p + rng.normal(0, 0.01, len(p))
    a, b = metrics.site_sums(y, better, site), metrics.site_sums(y, p, site)
    assert metrics.paired(a, b, 300)["rmse"]["excludes_zero"] and metrics.paired(a, b, 300)["rmse"]["diff"] < 0
    assert not metrics.paired(metrics.site_sums(y, same, site), b, 300)["rmse"]["excludes_zero"]


# ── reference methods ────────────────────────────────────────────────────────
def test_nearest_and_idw_on_three_sensors_in_a_line():
    days = pd.date_range("2024-01-01", periods=3)
    rows = [(s, d, pm, 31.0, lon) for s, lon, pm in ((1, -97.0, 10.0), (2, -96.9, 20.0), (3, -96.0, 40.0)) for d in days]
    df = pd.DataFrame(rows, columns=["sensor_id", "date", "pm25", "latitude", "longitude"])
    df["in_tx"] = True
    df["temperature"] = 20.0
    ds = Dataset(df, "line", features=["temperature", *C.NEIGHBOR_FEATURES], apply_qc=False)
    rows0 = np.where(ds.si == 0)[0]
    e, ok = baselines.nearest(ds, rows0, ds.pool_ok, 0.0)
    assert ok.all() and (e == 20.0).all()
    e, _ = baselines.nearest(ds, rows0, ds.pool_ok, 30.0)          # sensor 2 is 9.5 km away: inside the buffer
    assert (e == 40.0).all()
    d12, d13 = ds.DK[0, 1], ds.DK[0, 2]
    want = (20 / d12 ** 2 + 40 / d13 ** 2) / (1 / d12 ** 2 + 1 / d13 ** 2)
    e, _ = baselines.idw(ds, rows0, ds.pool_ok, 0.0)
    np.testing.assert_allclose(e, want)


def test_kriging_weights_match_pykrige():
    pykrige = pytest.importorskip("pykrige.ok")
    rng = np.random.default_rng(4)
    k, nugget, psill, rg = 8, 0.5, 6.0, 80.0
    x, yv = rng.uniform(0, 200, k), rng.uniform(0, 200, k)
    z = rng.normal(10, 3, k)
    x0, y0 = 90.0, 110.0
    Dnn = np.hypot(x[:, None] - x[None, :], yv[:, None] - yv[None, :])[None]
    d0 = np.hypot(x - x0, yv - y0)[None]
    w = baselines.ok_weights(Dnn, d0, nugget, psill, rg, np.ones((1, k), bool))
    mine = float((w * z).sum())
    # pykrige's exponential model is nugget + psill * (1 - exp(-h / (range / 3)))
    ok = pykrige.OrdinaryKriging(x, yv, z, variogram_model="exponential",
                                 variogram_parameters={"psill": psill, "range": 3 * rg, "nugget": nugget})
    theirs = float(ok.execute("points", np.array([x0]), np.array([y0]))[0][0])
    assert w.sum() == pytest.approx(1.0)
    assert mine == pytest.approx(theirs, abs=1e-6)


def test_kriging_ignores_missing_neighbours():
    rng = np.random.default_rng(1)
    x, yv = rng.uniform(0, 100, 6), rng.uniform(0, 100, 6)
    Dnn = np.hypot(x[:, None] - x[None, :], yv[:, None] - yv[None, :])
    d0 = np.hypot(x - 50, yv - 50)
    valid = np.array([True, True, False, True, False, True])
    w = baselines.ok_weights(Dnn[None], d0[None], 0.3, 5.0, 60.0, valid[None])[0]
    w_sub = baselines.ok_weights(Dnn[np.ix_(valid, valid)][None], d0[valid][None], 0.3, 5.0, 60.0,
                                 np.ones((1, 4), bool))[0]
    assert (w[~valid] == 0).all()
    np.testing.assert_allclose(w[valid], w_sub, atol=1e-9)
    empty = baselines.ok_weights(Dnn[None], d0[None], 0.3, 5.0, 60.0, np.zeros((1, 6), bool))
    assert (empty == 0).all()


def test_variogram_fit_recovers_a_rising_curve():
    ds = dataset(synthetic(n_sensors=60, n_days=200, seed=8))
    nugget, psill, rg = baselines.fit_variogram(ds, ds.target_ok)
    assert nugget >= 0 and psill > 0 and 5 <= rg <= 5000


# ── descriptive measurements ─────────────────────────────────────────────────
def test_pair_correlation_matches_numpy():
    ds = dataset(synthetic(n_sensors=6, n_days=200, seed=6), cap=None)
    d, r, n = analysis.pair_correlations(ds, min_days=50)
    a, b = ds.M[:, 0] > 0, ds.M[:, 1] > 0
    both = a & b
    want = np.corrcoef(ds.Y[both, 0], ds.Y[both, 1])[0, 1]
    i = int(np.argmin(np.abs(d - ds.DK[0, 1])))
    assert r[i] == pytest.approx(want) and n[i] == both.sum()


def test_weighted_curve_brackets_and_weights():
    y, p, site = _scored()
    sums = {b: metrics.site_sums(y, y + (p - y) * (1 + b / 100.0), site, np.full(len(y), y.mean()))
            for b in C.BUFFERS_KM}
    shares = [0.3, 0.3, 0.2, 0.1, 0.05, 0.03, 0.02]
    out = analysis.weighted_curve(sums, shares, 50)
    assert sum(out["shares"]) == pytest.approx(1.0)
    assert out["conservative"]["mae"] > out["optimistic"]["mae"]       # errors grow with the buffer here
    assert out["optimistic"]["ci95"]["mae"][0] <= out["optimistic"]["mae"] <= out["optimistic"]["ci95"]["mae"][1]


def test_capped_pair_correlation_leaves_out_the_high_readings():
    df = synthetic(n_sensors=6, n_days=200, seed=6)
    df.loc[df.index[::17], "pm25"] += 80.0                    # some very high days
    ds = dataset(df, cap=None)
    d, r, n = analysis.pair_correlations(ds, min_days=50, max_pm=75.0)
    both = (ds.M[:, 0] > 0) & (ds.M[:, 1] > 0) & (ds.Y[:, 0] <= 75) & (ds.Y[:, 1] <= 75)
    want = np.corrcoef(ds.Y[both, 0], ds.Y[both, 1])[0, 1]
    i = int(np.argmin(np.abs(d - ds.DK[0, 1])))
    assert r[i] == pytest.approx(want) and n[i] == both.sum()
    _, r_all, _ = analysis.pair_correlations(ds, min_days=50)
    assert not np.allclose(r_all, r)


# ── the training cap, the screening window and the prediction cache ──────────
def _with_high_days(seed=0):
    df = synthetic(n_sensors=40, n_days=150, seed=seed)
    rng = np.random.default_rng(seed + 100)
    hit = rng.random(len(df)) < 0.02
    df.loc[hit, "pm25"] = df.loc[hit, "pm25"] + 90.0          # about 2% of days far above the cap
    return df, int(hit.sum())


def test_scoring_every_day_changes_the_scoring_and_not_the_training(monkeypatch, tmp_path):
    monkeypatch.setattr(C, "PRED_CACHE", str(tmp_path))
    df, n_high = _with_high_days()
    capped = Dataset(df, "syn_capped", features=SMALL, apply_qc=False, cap=75.0)
    every = Dataset(df, "syn_allrows", features=SMALL, apply_qc=False, cap=None, train_cap=75.0)
    assert every.n == capped.n + n_high and int((~every.trainable).sum()) == n_high
    assert capped.trainable.all()
    for fold in protocols.build(every, "block_b25"):
        tr, te = protocols.fold_rows(every, fold)
        assert every.y[tr].max() <= 75.0                      # never trained on
        assert (every.y[te] > 75.0).any() or not (every.y[fold.test_sensors[every.si]] > 75).any()
    a = run.run_protocol(capped, "block_b25", ["rf80"], with_kriging=False, n_boot=0, verbose=False)
    b = run.run_protocol(every, "block_b25", ["rf80"], with_kriging=False, n_boot=0, verbose=False)
    assert b["scored_rows"] == {"all": every.n, "above_train_cap": n_high, "train_cap": 75.0}
    same = b["methods_rows_at_or_below_train_cap"]
    for m in ("rf80", "baseline:idw", "baseline:nbr50"):
        assert same[m]["n_rows"] == a["methods"][m]["n_rows"]
        assert same[m]["r2"] == pytest.approx(a["methods"][m]["r2"], abs=1e-9)     # the same model, the same rows
        assert same[m]["mae"] == pytest.approx(a["methods"][m]["mae"], abs=1e-9)
    assert b["methods"]["rf80"]["n_rows"] == every.n
    assert b["methods"]["rf80"]["rmse"] > a["methods"]["rf80"]["rmse"]              # the high days are hard


def test_per_fold_scores_add_up(monkeypatch, tmp_path):
    monkeypatch.setattr(C, "PRED_CACHE", str(tmp_path))
    ds = Dataset(synthetic(), "syn_folds", features=SMALL, apply_qc=False)
    res = run.run_protocol(ds, "block_b25", ["rf80"], with_kriging=False, n_boot=0, verbose=False)
    pf = res["methods"]["rf80"]["per_fold"]
    assert sum(f["n_rows"] for f in pf) == res["methods"]["rf80"]["n_rows"]
    sse = sum(f["rmse"] ** 2 * f["n_rows"] for f in pf)
    assert np.sqrt(sse / res["methods"]["rf80"]["n_rows"]) == pytest.approx(res["methods"]["rf80"]["rmse"])
    p = res["paired"]["baseline:idw"]
    assert 0 <= p["folds_with_lower_rmse_than_reference"] <= p["folds_compared"] == len(pf)


def test_each_protocol_block_says_when_it_was_computed_and_what_it_carried_over(monkeypatch, tmp_path):
    from pipeline.validation import cli, datasets, figures
    monkeypatch.setattr(C, "PRED_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(C, "RESULTS", str(tmp_path / "results"))
    ds = Dataset(synthetic(), "syn_cli", features=SMALL, apply_qc=False)
    monkeypatch.setattr(datasets, "get", lambda name: ds)
    args = ["run", "--dataset", "v4", "--models", "rf80", "--protocols", "block_b25", "--out", "t",
            "--no-monitors", "--no-kriging", "--n-boot", "0"]
    cli.main(args)
    path = tmp_path / "results" / "t.json"
    doc = json.loads(path.read_text())
    blk = doc["protocols"]["block_b25"]
    assert blk["made_at"]["git_commit_at_run"] == doc["meta"]["git_commit_at_run"]
    assert "carried_over" not in blk
    # a score left in the file by an earlier run, on other code, is kept and named
    blk["methods"]["older"] = dict(blk["methods"]["rf80"], r2=0.5)
    blk["made_at"] = {"git_commit_at_run": "0" * 40, "uncommitted_source_files_at_run": 3}
    path.write_text(json.dumps(doc))
    cli.main(args)
    blk = json.loads(path.read_text())["protocols"]["block_b25"]
    assert blk["methods"]["older"]["r2"] == 0.5
    assert blk["carried_over"]["methods"] == ["older"]
    assert blk["carried_over"]["made_at"]["uncommitted_source_files_at_run"] == 3
    assert blk["made_at"]["git_commit_at_run"] != "0" * 40
    s = cli._stamp("seeds", t={"git_commit_at_run": "x"})
    assert s["written_by"].endswith("cli seeds") and s["inputs"] == {"t": {"git_commit_at_run": "x"}}
    assert "git_commit_at_run" in s and "uncommitted_source_files_at_run" in s
    # a figure names the results file it was drawn from, and that file's commit
    curve = {"protocols": {"block_b%d" % b: {"methods": {
        "rf80": {"r2": 0.7 - b / 500, "ci95": {"r2": [0.6, 0.8]}, "n_rows": 10, "n_sites": 2},
        "baseline:kriging": {"r2": 0.72 - b / 400}}} for b in C.BUFFERS_KM},
        "meta": {"git_commit_at_run": "c" * 40, "uncommitted_source_files_at_run": 0}}
    (tmp_path / "results" / "fig.json").write_text(json.dumps(curve))
    monkeypatch.setattr(figures, "FIG_DIR", str(tmp_path / "fig"))
    from PIL import Image
    src = Image.open(figures.distance_curve("fig", "v4", "rf80")).text["Source"]
    assert "fig.json" in src and "c" * 40 in src and "uncommitted_source_files_at_run 0" in src


def test_cached_predictions_are_dropped_when_anything_they_depend_on_changes(monkeypatch, tmp_path):
    from pipeline.validation import models
    monkeypatch.setattr(C, "PRED_CACHE", str(tmp_path))
    df, _ = _with_high_days(seed=3)
    ds = Dataset(df, "syn_cache", features=SMALL, apply_qc=False)
    run.run_protocol(ds, "block_b25", ["rf80"], with_kriging=False, n_boot=0, verbose=False, check_leaks=False)
    assert run.load_pred(ds, "block_b25", "rf80") is not None
    assert run.load_pred(ds, "block_b25", "baseline:idw") is not None
    # 1. a reading that is only ever a NEIGHBOUR (above the cap) changes
    df2 = df.copy()
    i = df2.index[df2["pm25"] > 75][0]
    df2.loc[i, "pm25"] += 5.0
    ds2 = Dataset(df2, "syn_cache", features=SMALL, apply_qc=False)
    assert (ds2.y == ds.y).all() and np.array_equal(ds2.X0, ds.X0, equal_nan=True)   # the old key saw no change
    assert run.load_pred(ds2, "block_b25", "rf80") is None
    # 2. the pool of sensors changes (one sensor screened out), nothing else
    ds3 = Dataset(df, "syn_cache", features=SMALL, apply_qc=False)
    ds3.pool_ok = ds3.pool_ok.copy()
    ds3.pool_ok[0] = False
    assert run.load_pred(ds3, "block_b25", "rf80") is None
    # 3. the model's settings change
    monkeypatch.setitem(models.SPECS, "rf80", lambda: models.RF(81))
    assert run.load_pred(ds, "block_b25", "rf80") is None
    assert run.load_pred(ds, "block_b25", "baseline:idw") is not None      # the reference method did not change
    # 4. a reference method's settings change
    monkeypatch.setattr(baselines, "IDW_MAX_KM", 200.0)
    assert run.load_pred(ds, "block_b25", "baseline:idw") is None


def test_model_descriptions_tell_the_candidates_apart():
    from pipeline.validation import models
    names = ["rf80", "rf300", "lgbm", "lgbm_l2", "lgbm_rowstop", "xgb", "xgb_l2", "cat", "blend4", "blend4_l2",
             "blend4_rowstop", "lgbm_datestop", "blend4_deployed"]
    seen = {n: models.describe(n) for n in names}
    assert len(set(seen.values())) == len(names)
    deployed = json.loads(seen["blend4_deployed"])["blend"]         # the recipe models/ was trained with
    assert deployed["rf"]["rf"]["n_estimators"] == 300
    assert all(deployed[b]["stop"] == "date" for b in ("lgbm", "xgb", "cat"))   # date: never refitted (Booster.fit)


def test_date_stopping_holds_out_the_latest_days_whatever_the_row_order():
    from pipeline.validation import models
    rng = np.random.default_rng(0)
    n = 2000
    days = rng.permutation(np.repeat(np.arange(200), 10))
    X = rng.normal(size=(n, 3))
    y = X[:, 0] + rng.normal(0, 0.1, n)
    seen = {}

    class Spy(models.Booster):
        def _fit_early(self, Xa, ya, Xb, yb):
            seen["fit"], seen["stop"] = Xa, Xb
            return None, 1
    Spy("lgbm", stop="date").fit(X, y, np.arange(n) % 7, days=days)
    stop_days = days[[int(np.where((X == r).all(1))[0][0]) for r in seen["stop"]]]
    fit_days = days[[int(np.where((X == r).all(1))[0][0]) for r in seen["fit"][:50]]]
    assert len(seen["stop"]) == n - max(int(n * 0.9), n - 50000) and stop_days.min() >= 180
    assert fit_days.max() < 180
    with pytest.raises(ValueError):
        models.Booster("lgbm", stop="date").fit(X, y, np.arange(n) % 7)
    feats = ["temperature", "nbr_pm25_50km"]
    assert models.describe("rf80+resid", feats) != models.describe("rf80", feats)
    assert models.describe("rf80") == models.describe("rf80")


def test_screening_through_a_year_uses_only_the_earlier_readings():
    df = synthetic(n_sensors=12, n_days=560, seed=7)
    df["date"] = df["date"] - pd.Timedelta(days=200)          # 2023-11-14 to 2025-05-26
    s0 = df["sensor_id"] == 1000
    early = df["date"].dt.year <= 2024
    df.loc[s0 & early, "pm25"] = 5.0                           # a stuck sensor through 2024 ...
    late = np.where(s0 & ~early)[0]
    df.loc[df.index[late], "pm25"] = np.where(np.arange(len(late)) % 2 == 0, 1.0, 30.0)   # ... that comes alive in 2025
    whole = Dataset(df, "syn_qc", features=SMALL, apply_qc=True)
    upto = Dataset(df, "syn_qc", features=SMALL, apply_qc=True, qc_through_year=2024)
    k = int(np.where(whole.sensors["sensor_id"] == 1000)[0][0])
    assert whole.pool_ok[k] and not upto.pool_ok[k]
    assert upto.pool_ok.sum() == whole.pool_ok.sum() - 1
    assert run.fingerprint(whole) != run.fingerprint(upto)


def test_seed_robustness_summary():
    def doc(seed, model, krig):
        return {"protocols": {"block_b50": {"seed": seed, "methods": {"rf80": {"r2": model},
                                                                      "baseline:kriging": {"r2": krig}}}}}
    out = analysis.seed_robustness({0: doc(0, 0.60, 0.62), 1: doc(1, 0.58, 0.61), 2: doc(2, 0.63, 0.62)},
                                   ["rf80", "baseline:kriging"], ["block_b50", "block_b100"])
    r = out["protocols"]["block_b50"]["rf80"]
    assert list(out["protocols"]) == ["block_b50"]
    assert r["min"] == 0.58 and r["max"] == 0.63 and r["mean"] == pytest.approx(0.6033333)
    assert r["seeds_where_model_beats_kriging"] == 1


# ── the interpolation estimate as a model input (a Phase 4 candidate) ────────
def test_idw_input_equals_the_idw_reference_method_and_obeys_the_buffer():
    feats = SMALL + ["idw_pm25"]
    ds = dataset(synthetic(n_sensors=50, seed=11), feats)
    j = ds.features.index("idw_pm25")
    for b in (0.0, 40.0):
        rows = np.where(ds.si < 8)[0]
        X, nb = features.assemble(ds, rows, ds.pool_ok, b)
        est, has = baselines.idw(ds, rows, ds.pool_ok, b)
        np.testing.assert_allclose(X[:, j], np.where(has, est, nb["day_mean"]), rtol=1e-5, atol=1e-5)
    # scrambling the row's own sensor and everything inside the buffer must not move it
    for name in ("loso10", "block_b25"):
        st = audit.structural(ds, protocols.build(ds, name)[0])
        assert st["train_ok"] and st["test_ok"]
    plain = dataset(synthetic(n_sensors=50, seed=11))
    assert "idw_pm25" not in features.neighbor_block(plain, np.arange(50), plain.pool_ok, 0.0)


# ── two tables compared on the sensor-days they share ────────────────────────
def test_compare_tables_matches_sensor_ids_held_as_text_and_as_numbers():
    """The production loader holds sensor ids as text and the repaired table
    as numbers; the comparison must still find every shared sensor-day."""
    df = synthetic(n_sensors=12, n_days=40, seed=3)
    a = dataset(df.assign(sensor_id=df["sensor_id"].astype(str)))
    b = dataset(df)
    assert a.sensors["sensor_id"].dtype == object and b.sensors["sensor_id"].dtype != object
    rng = np.random.default_rng(0)
    pa, pb = a.y + rng.normal(0, 1, a.n), b.y + rng.normal(0, 2, b.n)
    out = analysis.compare_tables(a, pa, b, pb, n_boot=20)
    assert out["common_rows"] == a.n == b.n and out["common_sensors"] == 12
    assert out["same_target_values"]
    assert out["b_minus_a"]["r2"]["diff"] < 0                     # b's predictions are the noisier
    assert list(analysis.sensor_key([101808, "101808", 101808.0, "abc"])) == ["101808"] * 3 + ["abc"]
