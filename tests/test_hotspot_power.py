"""The power calculation behind the hotspot test draft
(pipeline/validation/hotspot_power.py), on SYNTHETIC numbers."""
import numpy as np
import pandas as pd
import pytest
from scipy import stats

from pipeline.validation import hotspot_power as H
from pipeline.validation.data import Dataset


def test_window_means_need_enough_days_and_follow_the_calendar():
    days = np.arange(28)
    d = np.r_[np.full(7, 1.0), np.full(7, 3.0), np.full(14, 5.0)]
    np.testing.assert_allclose(H.window_means(days, d, 1), [1, 3, 5, 5])
    np.testing.assert_allclose(H.window_means(days, d, 2), [2, 5])
    keep = np.r_[np.arange(0, 4), np.arange(7, 28)]                 # the first week has 4 of 7 days: dropped
    np.testing.assert_allclose(H.window_means(days[keep], d[keep], 1), [3, 5, 5])


def test_both_designs_cancel_a_constant_offset():
    days = np.arange(400)
    for d in (np.full(400, 2.5), np.full(400, -6.0)):
        for w in (1, 4, 12):
            e = H.design_errors(days, d, 400, w)
            assert len(e["crossover"]) == 400 // (7 * w)
            assert len(e["colocate_first"]) == 400 // (7 * w + 14)
            np.testing.assert_allclose(e["crossover"], 0.0, atol=1e-12)
            np.testing.assert_allclose(e["colocate_first"], 0.0, atol=1e-12)


def test_a_slow_drift_costs_each_design_what_the_algebra_says():
    """SYNTHETIC: the two units drift apart by g per day. A swap at the
    midpoint of n days reports -g n / 4; learning the offset over c days and
    measuring over the next n reports g (c + n) / 2. The first version of the
    script measured block means around the whole record's mean, which for a
    drift over years is far larger than either."""
    g, days = 0.002, np.arange(1500)
    d = 1.0 + g * days
    e = H.design_errors(days, d, 1500, 12)
    np.testing.assert_allclose(e["crossover"], -g * 84 / 4)
    np.testing.assert_allclose(e["colocate_first"], g * (14 + 84) / 2)


def test_the_design_noise_of_independent_days_matches_the_formula():
    """SYNTHETIC: two sensors reading the same air with independent unit noise
    of SD 1 (daily difference SD sqrt 2) and a constant offset."""
    rng = np.random.default_rng(0)
    n = 2000
    air = 8 + rng.normal(0, 3, n)
    rows = []
    for sid, off in ((1, 0.0), (2, 1.5)):
        for t in range(n):
            rows.append((sid, pd.Timestamp("2021-01-01") + pd.Timedelta(days=t), max(0.0, air[t] + off + rng.normal(0, 1.0)),
                         30.0 + 0.001 * sid, -97.0))
    df = pd.DataFrame(rows, columns=["sensor_id", "date", "pm25", "latitude", "longitude"])
    df["in_tx"] = True
    ds = Dataset(df, "syn", features=["latitude"], apply_qc=False)
    (pair,) = H.close_pairs(ds)
    assert pair["km"] < 0.2 and abs(abs(pair["offset"]) - 1.5) < 0.1
    assert pair["sd_daily"] == pytest.approx(np.sqrt(2.0), rel=0.06)       # two independent unit errors
    summ = H.describe_pairs([pair])
    cross, first = H.design_rms(summ, "crossover"), H.design_rms(summ, "colocate_first")
    for w in (1, 4):
        n = 7 * w
        h = n // 2
        assert cross[w] == pytest.approx(np.sqrt((2.0 / h + 2.0 / (n - h)) / 4), rel=0.15)
        assert first[w] == pytest.approx(np.sqrt(2.0 / n + 2.0 / 14), rel=0.15)
    assert abs(summ["design_error"]["crossover"]["4"]["mean_error"]) < 0.1


def test_the_smallest_disagreement_follows_the_stated_formula():
    summ = {"design_error": {"crossover": {"12": {"rms_error": 0.3}}, "colocate_first": {"12": {"rms_error": 0.6}}}}
    windows = {12: np.array([[0, 0.5], [0, 1.2], [1, 3.0], [2, 0.1]])}
    tab = H.detectable(summ, windows)
    z = stats.norm.ppf(0.95)
    cell = tab["12"]["1"]
    assert cell["crossover"]["smallest_disagreement"] == pytest.approx(2 * z * 0.3)
    assert cell["colocate_first"]["smallest_disagreement"] == pytest.approx(2 * z * 0.6)
    assert tab["12"]["3"]["crossover"]["smallest_disagreement"] == pytest.approx(2 * z * 0.3 / np.sqrt(3))
    x = cell["crossover"]["dfw"]
    assert (x["windows"], x["windows_at_or_above"], x["pairs_with_a_window_at_or_above"]) == (4, 2, 2)   # 1.2 and 3.0
    y = cell["colocate_first"]["dfw"]
    assert (y["windows_at_or_above"], y["pairs_with_a_window_at_or_above"]) == (1, 1)                     # 3.0 only
    assert x["max"] == 3.0 and x["pairs"] == 3


@pytest.mark.parametrize("p", [0.7, 0.8, 0.9])
def test_pairs_for_the_sign_test_match_a_direct_count(p):
    got = H.pairs_needed(p)
    n, hi = got["pairs"], got["reject_if_wins_at_least"]
    k = np.arange(n + 1)
    pmf0, pmf1 = stats.binom.pmf(k, n, 0.5), stats.binom.pmf(k, n, p)
    reject = (k >= hi) | (k <= n - hi)
    assert pmf0[reject].sum() <= 0.05                       # the test really has size 5% or less
    assert pmf1[reject].sum() == pytest.approx(got["power"]) and got["power"] >= 0.80
    # every larger number of pairs keeps the power, and one fewer would not
    assert all(H.sign_test_power(m, p)[0] >= 0.80 for m in range(n, 400 + 1))
    assert H.sign_test_power(n - 1, p)[0] < 0.80
    assert got["first_n_with_the_power"] <= n


def test_the_power_sawtooth_is_not_reported_as_enough():
    """At a 0.8 win rate, 20 pairs have the power but 21 and 22 lose it."""
    assert H.sign_test_power(20, 0.8)[0] >= 0.80 > H.sign_test_power(21, 0.8)[0]
    got = H.pairs_needed(0.8)
    assert got["first_n_with_the_power"] == 20 and got["pairs"] > 22


def test_a_noisy_pair_needs_more_pairs():
    rms = {12: 0.9}
    out = H.noisy_sign_test(rms, {"small": 0.2, "large": 2.0})
    small, large = out["by_size_of_disagreement"]["small"], out["by_size_of_disagreement"]["large"]
    se = 0.9 / np.sqrt(3)
    assert small["chance_the_right_method_is_nearer"] == pytest.approx(stats.norm.cdf(0.2 / (2 * se)))
    assert 0.5 < small["chance_the_right_method_is_nearer"] < large["chance_the_right_method_is_nearer"] < 1
    assert small["pairs"] is None or small["pairs"] > large["pairs"]
