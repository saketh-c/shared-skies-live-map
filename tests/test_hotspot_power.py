"""The power calculation behind the hotspot test draft
(pipeline/validation/hotspot_power.py), on SYNTHETIC numbers."""
import numpy as np
import pandas as pd
import pytest
from scipy import stats

from pipeline.validation import hotspot_power as H
from pipeline.validation.data import Dataset


def test_block_means_need_enough_days_and_follow_the_calendar():
    days = np.arange(28)
    d = np.r_[np.full(7, 1.0), np.full(7, 3.0), np.full(14, 5.0)]
    np.testing.assert_allclose(H._block_means(days, d, 1), [1, 3, 5, 5])
    np.testing.assert_allclose(H._block_means(days, d, 2), [2, 5])
    keep = np.r_[np.arange(0, 4), np.arange(7, 28)]                 # the first week has 4 of 7 days: dropped
    np.testing.assert_allclose(H._block_means(days[keep], d[keep], 1), [3, 5, 5])


def test_pooled_sd_uses_each_pairs_own_mean():
    a, b = np.array([1.0, 3.0]), np.array([10.0, 14.0, 12.0])
    sd, dof = H._pooled_sd([a, b])
    assert dof == 3
    assert sd == pytest.approx(np.sqrt((2.0 + 8.0) / 3))
    assert H._pooled_sd([np.array([1.0])]) == (None, 0)


def test_w_week_noise_of_independent_days_shrinks_like_root_n():
    """SYNTHETIC: two sensors reading the same air with independent unit noise."""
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
    sd = H.block_sd(summ)
    for w in (1, 4):
        assert sd[w] == pytest.approx(np.sqrt(2.0 / (7 * w)), rel=0.15)


def test_the_smallest_disagreement_follows_the_stated_formula():
    sd = {2: 0.6, 12: 0.3}
    tab = H.detectable(sd, [0.5, 1.2, 3.0])
    z = stats.norm.ppf(0.95)
    cell = tab["12"]["1"]
    assert cell["crossover"]["smallest_disagreement"] == pytest.approx(2 * z * 0.3)
    assert cell["colocate_first"]["smallest_disagreement"] == pytest.approx(2 * z * np.sqrt(0.3 ** 2 + 0.6 ** 2))
    assert tab["12"]["3"]["crossover"]["smallest_disagreement"] == pytest.approx(2 * z * 0.3 / np.sqrt(3))
    assert cell["crossover"]["dfw_pairs_disagreeing_at_least_this_much"] == 2       # 1.2 and 3.0
    assert cell["colocate_first"]["dfw_pairs_disagreeing_at_least_this_much"] == 1  # 3.0 only


@pytest.mark.parametrize("p", [0.7, 0.8, 0.9])
def test_pairs_for_the_sign_test_match_a_direct_count(p):
    got = H.pairs_needed(p)
    n, hi = got["pairs"], got["reject_if_wins_at_least"]
    k = np.arange(n + 1)
    pmf0, pmf1 = stats.binom.pmf(k, n, 0.5), stats.binom.pmf(k, n, p)
    reject = (k >= hi) | (k <= n - hi)
    assert pmf0[reject].sum() <= 0.05                       # the test really has size 5% or less
    assert pmf1[reject].sum() == pytest.approx(got["power"]) and got["power"] >= 0.80
    smaller = H.pairs_needed(p, n_max=n - 1)                 # and no smaller number of pairs would do
    assert smaller["pairs"] is None


def test_a_noisy_pair_needs_more_pairs():
    sd = {12: 0.9}
    out = H.noisy_sign_test(sd, {"small": 0.2, "large": 2.0})
    small, large = out["by_size_of_disagreement"]["small"], out["by_size_of_disagreement"]["large"]
    se = 0.9 / np.sqrt(3)
    assert small["chance_the_right_method_is_nearer"] == pytest.approx(stats.norm.cdf(0.2 / (2 * se)))
    assert 0.5 < small["chance_the_right_method_is_nearer"] < large["chance_the_right_method_is_nearer"] < 1
    assert small["pairs"] is None or small["pairs"] > large["pairs"]
