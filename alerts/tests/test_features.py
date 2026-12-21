"""Shared feature module: cleaning, correction, NowCast, labels, freshness and features (spec 1.3 to 1.5)."""
import numpy as np
import pandas as pd
import pytest

from alerts import aqi, config as C, features as F


def test_vectorised_nowcast_equals_the_scalar_reference():
    rng = np.random.default_rng(1)
    x = rng.gamma(2, 9, size=(800, 4))
    x[rng.random(x.shape) < 0.3] = np.nan
    x[100:105, 0] = 0.0
    got = F.nowcast_wide(x)
    ref = np.column_stack([aqi.nowcast_series(x[:, s]) for s in range(x.shape[1])])
    assert np.array_equal(np.isnan(got), np.isnan(ref))
    assert np.nanmax(np.abs(got - ref)) == 0.0


def test_nowcast_constant_and_two_of_three_rule():
    x = np.full(30, 20.0)
    assert np.all(F.nowcast_wide(x)[1:] == 20.0)
    y = np.full(30, 20.0)
    y[[28, 29]] = np.nan                      # only 1 of the 3 most recent hours valid at t=29
    assert np.isnan(F.nowcast_wide(y)[29])
    y[28] = 20.0                              # 2 of 3 valid
    assert F.nowcast_wide(y)[29] == 20.0


def test_cleaning_matches_the_scalar_rules_and_drops_bad_hours():
    a = np.array([10.0, 10.0, 10.0, 100.0, np.nan, 3.0])
    b = np.array([10.0, 16.0, 30.0, 40.0, 10.0, 0.0])
    r = F.clean_and_correct(a, b, np.full(6, 50.0), np.full(6, 30.0))
    for i in range(6):
        ok = bool(np.isfinite(a[i]) and np.isfinite(b[i]) and aqi.ab_agree(a[i], b[i]))
        assert ok == bool(np.isfinite(r["pm"][i]))
    assert r["missing"][4] and not r["disagree"][4]
    # 10 vs 16: |A-B| = 6 > 5 but 6/13 = 46% < 61%, kept; 10 vs 30: 20 > 5 and 100% > 61%, dropped
    assert np.isfinite(r["pm"][1]) and r["disagree"][2]
    assert r["pm"][0] == pytest.approx(0.524 * 10 - 0.0862 * 50 + 5.75)


def test_range_rule_drops_stuck_hours_and_counts_them_apart_from_the_other_rules():
    a = np.array([2479.0, 1000.0, 1000.1, 5.0, np.nan, 2500.0, 900.0])
    b = np.array([2470.0, 990.0, 1000.1, 3000.0, 2000.0, 10.0, 1300.0])
    r = F.clean_and_correct(a, b, np.full(7, 50.0), np.full(7, 30.0))
    # 0: stuck and agreeing; 1: at the limit (kept); 2: just above; 3 and 5: the A/B rule already
    # drops them; 4: a channel missing; 6: 900 vs 1300 agree (36% of the mean) but B is above
    assert list(r["above_range"]) == [True, False, True, False, False, False, True]
    assert list(r["disagree"]) == [False, False, False, True, False, True, False]
    assert list(r["missing"]) == [False, False, False, False, True, False, False]
    assert list(np.isfinite(r["pm"])) == [False, True, False, False, False, False, False]
    assert not r["rh_fallback"].any()
    flags = np.stack([r["missing"], r["disagree"], r["above_range"]])
    assert (flags.sum(axis=0) <= 1).all()         # one reason per dropped hour, so the counts add up
    for i in range(len(a)):                         # the same decision as the scalar rules in alerts.aqi
        assert bool(np.isfinite(r["pm"][i])) == bool(np.isfinite(aqi.pa_cf1(a[i], b[i])))


def test_rh_fallback_only_when_the_sensor_humidity_is_missing_or_invalid():
    a = b = np.full(4, 20.0)
    hum = np.array([40.0, np.nan, 0.0, 130.0])
    r = F.clean_and_correct(a, b, hum, np.full(4, 70.0))
    assert list(r["rh_used"]) == [40.0, 70.0, 70.0, 70.0]
    assert list(r["rh_fallback"]) == [False, True, True, True]


def test_labels_need_all_three_future_hours():
    nc = np.array([10, 20, 30, 36, 10, np.nan, 50, 10, 10, 10], dtype=float)
    y = F.labels(nc, C.LEVEL1)
    assert y[0] == 1 and y[1] == 1                        # 36 at index 3 is within t+1..t+3
    assert np.isnan(y[2]) and np.isnan(y[3]) and np.isnan(y[4])   # the NaN at index 5 is in their window
    assert y[5] == 1 and y[6] == 0 and np.isnan(y[7])     # 50 ahead; all low; runs past the end


def test_fresh_rule_allows_two_hours():
    pm = np.array([1.0, np.nan, np.nan, np.nan, 2.0])
    assert list(F.fresh(pm[:, None])[:, 0]) == [True, True, True, False, True]


def test_fireworks_flag_hours():
    t = pd.DatetimeIndex(["2026-07-04 21:00", "2026-07-05 02:00", "2026-07-06 05:00", "2026-07-06 06:00",
                          "2026-07-04 12:00", "2026-12-31 23:00", "2027-01-02 01:00", "2027-01-02 07:00",
                          "2026-07-03 17:00", "2026-07-03 18:00"]).tz_localize(C.LOCAL_TZ)
    assert list(F.fireworks_flag(t)) == [1, 1, 1, 0, 0, 1, 1, 0, 0, 1]


def test_least_squares_slope_on_a_line():
    col = np.arange(20, dtype=float) * 2.5
    win = np.stack([F.shifted(col, i) for i in range(4)])
    assert np.allclose(F._ls_slope(win)[3:], 2.5)


def _tiny():
    times = pd.date_range("2026-07-01", periods=6, freq="h", tz="UTC")
    lat = np.array([32.80, 32.81, 32.80])          # sensor 1 is 1.1 km north of sensor 0; sensor 2 is 8.4 km east
    lon = np.array([-96.80, -96.80, -96.71])
    pm = np.array([[10, 20, 30], [11, 22, 33], [12, 24, 36], [13, 26, 39], [14, 28, 42], [15, 30, 45]], dtype=float)
    wx = {v: np.full((6, 3), 1.0) for v in F.WEATHER_VARS}
    wx["w_wind_dir"] = np.full((6, 3), 90.0)       # wind from the east
    rows = np.zeros((6, 3), bool)
    rows[5] = True
    return times, lat, lon, pm, wx, rows


def test_neighbor_and_upwind_features():
    times, lat, lon, pm, wx, rows = _tiny()
    df = F.build(times, [1, 2, 3], lat, lon, pm, np.full((6, 3), 50.0), wx, rows).set_index("sensor_index")
    assert list(df.columns[1:]) == list(F.FEATURES)
    s0 = df.loc[1]
    assert s0["nbr2_count"] == 1 and s0["nbr2_mean"] == 30 and s0["nbr2_max"] == 30
    assert s0["nbr10_count"] == 2 and s0["nbr10_mean"] == pytest.approx(37.5) and s0["nbr10_max"] == 45
    assert s0["nbr2_change1h"] == pytest.approx(2.0) and s0["nbr10_change1h"] == pytest.approx(2.5)
    assert s0["upwind_mean"] == 45                 # only the eastern sensor is upwind of an east wind
    assert df.loc[2, "upwind_mean"] == 45
    assert np.isnan(df.loc[3, "upwind_mean"])      # nothing lies east of the eastern sensor
    assert s0["pm_lag0"] == 15 and s0["pm_lag5"] == 10 and np.isnan(s0["pm_lag6"])
    assert s0["slope_3h"] == pytest.approx(1.0) and s0["max_12h"] == 15


def test_weather_is_taken_at_the_end_of_the_hour():
    times = pd.date_range("2026-07-01", periods=3, freq="h", tz="UTC")
    frame = pd.DataFrame({"time_utc": pd.date_range("2026-07-01", periods=5, freq="h", tz="UTC"),
                          **{v: np.arange(5, dtype=float) for v in F.WEATHER_VARS}})
    wx = F.weather_wide(times, {"c": frame}, ["c"])
    assert list(wx["w_temp"][:, 0]) == [1.0, 2.0, 3.0]
