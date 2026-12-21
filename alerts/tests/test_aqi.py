"""Spec 1.3 unit tests: cleaning, correction, NowCast and AQI."""
import math

import numpy as np
import pytest

from alerts import aqi


# ── A/B rule ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("a,b,keep", [
    (10.0, 15.0, True),        # |A-B| = 5 exactly: not > 5, kept
    (10.0, 15.1, True),        # |A-B| > 5 but 5.1 / 12.55 = 41% <= 61%: kept
    (2.0, 8.0, False),         # |A-B| = 6 > 5 and 6 / 5 = 120% > 61%: dropped
    (34.75, 65.25, True),      # |A-B| = 30.5, mean 50: exactly 61%, not > 61%: kept
    (34.5, 65.5, False),       # |A-B| = 31, mean 50: 62% > 61%: dropped
    (0.0, 0.0, True),          # both zero
    (0.0, 4.9, True),          # |A-B| <= 5 although the relative gap is 200%
    (np.nan, 10.0, False),     # a channel missing
    (10.0, np.nan, False),
    (np.nan, np.nan, False),
])
def test_ab_rule(a, b, keep):
    assert bool(aqi.ab_agree(a, b)) is keep
    v = aqi.pa_cf1(a, b)
    if keep:
        assert v == pytest.approx((a + b) / 2)
    else:
        assert np.isnan(v)


def test_ab_rule_none_counts_as_missing():
    assert not bool(aqi.ab_agree(np.array([None], dtype=float), np.array([3.0])))


# ── Range rule (added to the spec's rules; DIFFERENCES_FROM_SPEC.md) ─────────
@pytest.mark.parametrize("a,b,keep", [
    (1000.0, 1000.0, True),    # at the limit: not above it, kept
    (1000.0, 995.0, True),
    (1000.1, 1000.1, False),   # just above, both channels: they agree, still dropped
    (2479.0, 2470.0, False),   # a stuck sensor: |A-B| = 9 but only 0.4%, so the A/B rule keeps it
    (900.0, 1300.0, False),    # one channel above: |A-B| = 400 is 36% of the mean, A/B rule keeps it
])
def test_range_rule(a, b, keep):
    assert bool(aqi.ab_agree(a, b))            # every case here passes the A/B rule
    assert bool(aqi.in_range(a, b)) is keep
    v = aqi.pa_cf1(a, b)
    if keep:
        assert v == pytest.approx((a + b) / 2)
    else:
        assert np.isnan(v)
    pm, _ = aqi.corrected_pm25(a, b, 50.0, 50.0)
    assert bool(np.isfinite(pm)) is keep


def test_range_rule_limit_is_the_documented_1000():
    from alerts import config as C
    assert C.PA_CF1_MAX == 1000.0


# ── Correction ───────────────────────────────────────────────────────────────
def test_correction_hand_worked():
    # A = 20, B = 22 -> PA_cf1 = 21; RH = 50:
    # 0.524 * 21 = 11.004; 0.0862 * 50 = 4.31; 11.004 - 4.31 + 5.75 = 12.444
    pm, rh = aqi.corrected_pm25(20.0, 22.0, 50.0, 70.0)
    assert float(pm) == pytest.approx(12.444, abs=1e-9)
    assert float(rh) == 50.0


def test_correction_uses_fallback_humidity_and_clips_at_zero():
    # sensor humidity missing -> Open-Meteo RH 90; PA_cf1 = 1:
    # 0.524 - 7.758 + 5.75 = -1.484 -> clipped to 0
    pm, rh = aqi.corrected_pm25(1.0, 1.0, np.nan, 90.0)
    assert float(rh) == 90.0
    assert float(pm) == 0.0


def test_correction_missing_when_channels_disagree():
    pm, _ = aqi.corrected_pm25(2.0, 8.0, 40.0, 40.0)
    assert np.isnan(pm)


# ── NowCast ──────────────────────────────────────────────────────────────────
def test_nowcast_constant_input_gives_the_constant():
    assert aqi.nowcast([20.0] * 12) == 20.0
    assert aqi.nowcast([7.3] * 12) == 7.3
    assert aqi.nowcast([0.0] * 12) == 0.0


def test_nowcast_two_of_three_most_recent_hours():
    base = [10.0] * 12
    assert aqi.nowcast([None, None] + base[2:]) is None          # 1 of 3
    assert aqi.nowcast([None, 10.0, None] + base[3:]) is None    # 1 of 3
    assert aqi.nowcast([10.0, None] + base[2:]) == 10.0          # 2 of 3
    assert aqi.nowcast([None, 10.0, 10.0] + [None] * 9) == 10.0  # 2 of 3, rest missing
    assert aqi.nowcast([float("nan"), float("nan"), 10.0] + base[3:]) is None


def test_nowcast_weight_floor_of_one_half():
    # max 50, min 0: w = 1 - 50/50 = 0, floored to 0.5.
    # NowCast = 50 / sum(0.5**i, i = 0..11) = 50 / 1.99951171875 = 25.006... -> 25.0
    v = aqi.nowcast([50.0] + [0.0] * 11)
    assert v == 25.0
    exact = 50.0 / sum(0.5 ** i for i in range(12))
    assert exact == pytest.approx(25.0061, abs=1e-4)


def test_nowcast_hand_worked_weight_above_the_floor():
    # [10, 8, 8, ..., 8]: w = 1 - (10 - 8) / 10 = 0.8;
    # num = 10 + 8 * sum(0.8**i, i = 1..11) = 39.2512...; den = 4.6564...; 8.4296 -> 8.4
    assert aqi.nowcast([10.0] + [8.0] * 11) == 8.4


def test_nowcast_skips_missing_hours_but_keeps_their_index():
    # hour 1 missing: weights still use i = hours ago
    vals = [12.0, None, 12.0, 6.0] + [None] * 8
    w = 1 - (12 - 6) / 12                      # 0.5
    exact = (12 * 1 + 12 * w ** 2 + 6 * w ** 3) / (1 + w ** 2 + w ** 3)
    assert aqi.nowcast(vals) == math.floor(exact * 10) / 10


def test_nowcast_uses_only_twelve_hours_and_truncates():
    vals = [20.0] * 12 + [500.0] * 5
    assert aqi.nowcast(vals) == 20.0
    assert aqi.truncate1(28.49) == 28.4
    assert aqi.truncate1(28.4) == 28.4
    assert aqi.truncate1(0.09) == 0.0


def test_nowcast_series_matches_the_single_window():
    rng = np.random.default_rng(0)
    x = rng.gamma(3, 4, 40)
    x[[5, 6, 17]] = np.nan
    s = aqi.nowcast_series(x)
    for t in range(40):
        want = aqi.nowcast(list(x[max(0, t - 11):t + 1][::-1]))
        assert (np.isnan(s[t]) and want is None) or s[t] == want


# ── AQI ──────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("c,want", [
    (28.4, 87), (9.0, 50), (9.1, 51), (35.5, 101), (55.5, 151),
    (0.0, 0), (35.4, 100), (55.4, 150), (125.4, 200), (125.5, 201),
    (225.4, 300), (225.5, 301), (325.4, 500),
])
def test_aqi_breakpoints(c, want):
    assert aqi.aqi(c) == want


def test_aqi_categories():
    assert aqi.category(9.0)["name"] == "Good"
    assert aqi.category(9.1)["name"] == "Moderate"
    assert aqi.category(35.5)["key"] == "usg"
    assert aqi.category(55.5)["name"] == "Unhealthy"
    assert aqi.category(125.5)["name"] == "Very Unhealthy"
    assert aqi.category(300.0)["name"] == "Hazardous"
    assert aqi.aqi(None) is None and aqi.category(float("nan")) is None
