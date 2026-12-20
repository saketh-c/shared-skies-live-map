"""The EPA-monitor test of the validation harness (pipeline/validation/monitors.py)
and the gridded-product comparison (compare_grids.py), on SYNTHETIC data built
here. No real sensor, monitor or model output is used."""
import numpy as np
import pandas as pd
import pytest

from pipeline.validation import audit, config as C, features, metrics, monitors
from pipeline.validation.data import Dataset, haversine_km

FEATS = ["humidity", "temperature", "latitude", "longitude", "dist_to_nearest_sensor",
         *C.NEIGHBOR_FEATURES, "hms_smoke", "month", "doy_sin"]
START = pd.Timestamp("2024-06-01")


def field(lat, lon, day):
    """The SYNTHETIC true PM2.5 field (mass scale): a daily level plus a gradient."""
    return 6.0 + 2.5 * np.sin(day / 9.0) + 1.2 * (lat - 31.0) + 0.6 * (lon + 97.0)


def synthetic(n_sensors=45, n_days=520, seed=0):
    """SYNTHETIC sensors that read 1.8 x the field + 1 (a PurpleAir-like scale)
    and SYNTHETIC monitors that read the field itself."""
    rng = np.random.default_rng(seed)
    lat, lon = rng.uniform(30.0, 33.0, n_sensors), rng.uniform(-99.0, -95.0, n_sensors)
    rows = []
    for s in range(n_sensors):
        for d in np.where(rng.random(n_days) > 0.12)[0]:
            pm = max(0.1, 1.8 * field(lat[s], lon[s], d) + 1.0 + rng.normal(0, 0.8))
            rows.append((2000 + s, START + pd.Timedelta(days=int(d)), pm, lat[s], lon[s], 40.0 + s, 20.0 + 0.01 * d))
    df = pd.DataFrame(rows, columns=["sensor_id", "date", "pm25", "latitude", "longitude", "humidity", "temperature"])
    df["in_tx"] = True
    for c, v in (("pressure", 1000.0), ("wind_speed", 3.0), ("precipitation", 0.0), ("hms_smoke", 0.0)):
        df[c] = v
    df["month"] = df["date"].dt.month
    df["doy_sin"] = np.sin(2 * np.pi * df["date"].dt.dayofyear / 365)
    mlat, mlon = rng.uniform(30.3, 32.7, 12), rng.uniform(-98.5, -95.5, 12)
    t = []
    for m in range(12):
        for d in np.where(rng.random(n_days) > 0.05)[0]:
            t.append(("M%02d" % m, START + pd.Timedelta(days=int(d)), field(mlat[m], mlon[m], d) + rng.normal(0, 0.3),
                      mlat[m], mlon[m], "Texas" if m < 10 else "Oklahoma"))
    truth = pd.DataFrame(t, columns=["site_id", "date", "truth", "lat", "lon", "state"])
    return df, truth


@pytest.fixture(scope="module")
def world():
    df, truth = synthetic()
    ds = Dataset(df, "synthetic", features=FEATS, apply_qc=False)
    mon = monitors.Monitors(ds, df, truth=truth, hms=pd.DataFrame({"point_id": ["M00"], "date": [START], "hms_smoke": [2]}),
                            aq=pd.DataFrame({"cell_lat": [0.0], "cell_lon": [0.0], "date": [START], "aod": [0.1], "cams_pm25": [1.0]}))
    return ds, df, truth, mon


def test_monitor_rows_line_up_with_the_table(world):
    ds, df, truth, mon = world
    assert mon.Q == 12 and mon.tx.sum() == 10 and mon.n == len(truth)
    i = 1234
    assert ds.days[mon.r[i]] == mon.date[i] and mon.site_id[i] == mon.sites["site_id"][mon.q[i]]
    assert mon.V[mon.r[i], mon.q[i]] == mon.y[i]
    assert mon.cols["hms_smoke"].sum() == 2                      # the one smoke row given, nothing else
    assert mon.cols["month"][i] == mon.date[i].month


def test_weather_comes_from_the_nearest_sensor_that_reported_that_day(world):
    ds, df, truth, mon = world
    by_day = {d: g for d, g in df.groupby("date")}
    for i in (5, 777, 3000, 4999):
        g = by_day[mon.date[i]]
        d = haversine_km(mon.lat[mon.q[i]], mon.lon[mon.q[i]], g["latitude"].to_numpy(), g["longitude"].to_numpy())
        j = int(np.argmin(d))
        assert mon.cols["humidity"][i] == pytest.approx(g["humidity"].to_numpy()[j])     # humidity encodes the sensor
        assert mon.weather_km[i] == pytest.approx(d[j])
        assert mon.cols["temp_x_humidity"][i] == pytest.approx(mon.cols["temperature"][i] * mon.cols["humidity"][i] / 100.0)


@pytest.mark.parametrize("b", [0.0, 25.0, 60.0])
def test_a_buffer_means_those_sensors_do_not_exist(world, b):
    ds, df, truth, mon = world
    X, nb = mon.inputs(ds, b, grand=5.0)
    near = (mon.D <= b).any(0) if b > 0 else np.zeros(ds.S, bool)
    if b > 0:
        assert near.any()
        cells = np.zeros((ds.T, ds.S), bool)
        cells[:, near] = True
        keepY, keepM = mon.pv.Y.copy(), mon.pv.M.copy()
        only_far = (mon.D > b).all(0)                             # sensors outside every monitor's buffer
        # scrambling every sensor that lies inside SOME monitor's buffer must not move a monitor
        # whose own buffer holds all of them: check monitor by monitor instead
        for q in range(mon.Q):
            mine = mon.D[q] <= b
            if not mine.any():
                continue
            mon.pv.Y[:, mine] += 1000.0
            X2, _ = mon.inputs(ds, b, grand=5.0)
            mon.pv.Y[:] = keepY
            rows = mon.q == q
            np.testing.assert_allclose(X2[rows], X[rows], rtol=0, atol=1e-5)
        assert (mon.pv.M == keepM).all() and only_far.sum() < ds.S
    j = ds.features.index("dist_to_nearest_sensor")
    want = np.where(mon.D > b, mon.D, np.inf).min(1) if b > 0 else mon.D.min(1)
    np.testing.assert_allclose(X[:, j], want[mon.q], rtol=1e-5)


def test_neighbour_features_at_a_monitor_equal_a_direct_count(world):
    ds, df, truth, mon = world
    X, nb = mon.inputs(ds, 0.0, grand=5.0)
    i = 2500
    g = df[df["date"] == mon.date[i]]
    d = haversine_km(mon.lat[mon.q[i]], mon.lon[mon.q[i]], g["latitude"].to_numpy(), g["longitude"].to_numpy())
    for R in (25, 50, 100):
        inside = d <= R
        assert nb["nbr_count_%dkm" % R][i] == inside.sum()
        if inside.any():
            assert nb["nbr_pm25_%dkm" % R][i] == pytest.approx(g["pm25"].to_numpy()[inside].mean())


def test_the_monitors_only_reference_never_uses_the_monitor_itself(world):
    ds, df, truth, mon = world
    a = mon.loo_idw(0.0)
    keep = mon.V.copy()
    mon.V[:, 3] += 500.0
    b = mon.loo_idw(0.0)
    mon.V[:] = keep
    own = mon.q == 3
    np.testing.assert_allclose(a[own], b[own])
    assert np.abs(a[~own] - b[~own]).max() > 1.0                   # the others did use it
    far = mon.loo_idw(80.0)
    assert np.isfinite(far).sum() <= np.isfinite(a).sum()


def test_scores_keep_the_two_scales_apart(world):
    ds, df, truth, mon = world
    pa_like = 1.8 * mon.y + 1.0                                   # perfect, but on the sensor scale
    sc, sums = monitors.score(mon, pa_like, n_boot=50)
    assert sc["raw"]["r2"] < 0.0 and sc["raw"]["bias"] > 3.0      # raw: badly off in level
    assert sc["rescaled"]["r2"] == pytest.approx(1.0, abs=1e-6)   # one line puts it right
    assert sc["line"]["slope"] == pytest.approx(1 / 1.8, rel=1e-6)
    te = mon.tx[mon.q] & (mon.year >= 2025)
    assert sc["raw"]["n_rows"] == te.sum() and sc["raw"]["n_sites"] == 10
    # the line is fitted on earlier years only: a shift confined to the test years is NOT absorbed
    shifted = pa_like + np.where(mon.year >= 2025, 4.0, 0.0)
    assert monitors.score(mon, shifted, n_boot=0)[0]["rescaled"]["bias"] == pytest.approx(4.0 / 1.8, rel=1e-3)


def test_end_to_end_on_synthetic_data(world):
    ds, df, truth, mon = world
    keep = {}
    res = monitors.run(ds, df, ["rf80"], buffers=(0, 50), n_boot=40, mon=mon, verbose=False, keep_predictions=keep)
    assert res["texas_sites"] == 10 and set(res["buffers"]) == {"0", "50"}
    b0 = res["buffers"]["0"]
    assert set(b0["methods"]) == {"rf80"} | {"baseline:" + r for r in monitors.REFERENCES}
    assert "rescaled" not in b0["methods"]["baseline:epa_idw"]
    # sensors read 1.8x the field: only the rescaled value can match the monitors
    assert b0["methods"]["rf80"]["rescaled"]["r2"] > 0.6 > b0["methods"]["rf80"]["raw"]["r2"]
    assert b0["methods"]["baseline:kriging"]["rescaled"]["r2"] > 0.6
    pair = b0["paired"]["baseline:kriging"]["rescaled"]["r2"]
    assert pair["diff"] == pytest.approx(pair["a"] - pair["b"]) and len(pair["ci95"]) == 2
    assert np.isfinite(keep[0]["rf80"]).all()


def test_gridded_products_are_scored_on_identical_rows(world, tmp_path):
    netCDF4 = pytest.importorskip("netCDF4")
    pytest.importorskip("pyproj")
    from pipeline.cmaq_adapter import GridSeries
    from pipeline.validation import compare_grids
    ds, df, truth, mon = world
    lat, lon = np.arange(29.95, 33.06, 0.02), np.arange(-99.05, -94.94, 0.02)
    days = pd.date_range("2025-03-01", "2025-04-29")              # the SYNTHETIC grid covers 60 days only
    p = tmp_path / "synthetic_grid.nc"
    with netCDF4.Dataset(p, "w") as nc:
        nc.setncattr("title", "SYNTHETIC grid written by tests/test_validation_monitors.py. Not model output.")
        for name, n in (("time", None), ("lat", len(lat)), ("lon", len(lon))):
            nc.createDimension(name, n)
        t = nc.createVariable("time", "f8", ("time",))
        t.units = "days since 2024-06-01"
        t[:] = (days - START).days
        la, lo = nc.createVariable("lat", "f8", ("lat",)), nc.createVariable("lon", "f8", ("lon",))
        la.units, lo.units = "degrees_north", "degrees_east"
        la[:], lo[:] = lat, lon
        v = nc.createVariable("PM25", "f4", ("time", "lat", "lon"))
        v.units = "ug/m3"
        LO, LA = np.meshgrid(lon, lat)
        for i, d in enumerate((days - START).days):
            v[i] = field(LA, LO, d)
    out = compare_grids.at_monitors(ds, df, {"perfect": GridSeries(p)}, model="rf80", n_boot=30, mon=mon)
    want = (mon.tx[mon.q] & mon.date.isin(days)).sum()
    assert out["identical_rows"] == want and out["first_day"] == "2025-03-01" and out["last_day"] == "2025-04-29"
    assert {m["raw"]["n_rows"] for m in out["methods"].values()} == {want}
    g = out["methods"]["grid:perfect"]
    assert g["scale"].startswith("mass") and "rescaled" not in g and g["raw"]["r2"] > 0.97
    assert out["paired"]["grid:perfect"]["rescaled"]["r2"]["diff"] > 0      # the true field beats the model


def test_point_features_match_the_sensor_path():
    """block_at at a sensor's own coordinates, with that sensor removed from
    the pool, is exactly the sensor's own leave-one-out neighbour block."""
    df, _ = synthetic(n_sensors=25, n_days=120, seed=4)
    ds = Dataset(df, "synthetic", features=FEATS, apply_qc=False)
    s = 7
    rows = np.where(ds.si == s)[0]
    a = features.neighbor_block(ds, rows, ds.pool_ok, 0.0, grand=5.0)
    pool = ds.pool_ok.copy()
    pool[s] = False
    D = haversine_km(ds.lat[[s]][:, None], ds.lon[[s]][:, None], ds.lat[None, :], ds.lon[None, :])
    b = features.block_at(ds, D, features.usable_at(D, pool, 0.0), ds.di[rows], np.zeros(len(rows), int), pool, 5.0)
    for k in C.NEIGHBOR_FEATURES + ["dist_to_nearest_sensor"]:
        np.testing.assert_allclose(a[k], b[k], rtol=1e-9, atol=1e-9, err_msg=k)
    assert audit.TRIPWIRE_R < 1 and metrics.SCORES
