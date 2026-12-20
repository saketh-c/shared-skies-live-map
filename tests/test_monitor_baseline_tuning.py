"""pipeline/validation/monitor_baseline_tuning.py on small made-up inputs."""
import numpy as np
import pandas as pd

from pipeline.validation import monitor_baseline_tuning as T


def test_monitors_only_matches_the_backtest_formula_and_never_uses_the_held_out_monitor():
    E, B = T._load("evaluate"), T._load("bt_common")
    rng = np.random.default_rng(0)
    n = 14
    lat, lon = 30 + rng.random(n) * 3, -98 + rng.random(n) * 3
    y = 8 + rng.random(n) * 6
    D = B.hav(lat[:, None], lon[:, None], lat[None, :], lon[None, :])
    F = B.fold_mask(D, "P1")
    out = T.monitors_only(D, F, y, E, (100.0, 150.0), (0.1,))
    assert set(out) == {"MO_L100_k0.1", "MO_L150_k0.1"}
    # by hand for monitor 0 at L = 150
    others = np.arange(1, n)
    g = np.median(y[others])
    w = np.exp(-(D[0, others] / 150.0) ** 2)
    expect = g + (w * (y[others] - g)).sum() / (w.sum() + 0.1)
    assert abs(out["MO_L150_k0.1"][0] - expect) < 1e-9
    # changing the held-out monitor's own reading must not move its prediction
    y2 = y.copy()
    y2[0] += 50.0
    out2 = T.monitors_only(D, F, y2, E, (150.0,), (0.1,))
    assert abs(out2["MO_L150_k0.1"][0] - out["MO_L150_k0.1"][0]) < 1e-9


def test_the_setting_is_chosen_on_the_tuning_period_only():
    mae_train = {"P1": {T.tag(100.0, 0.1): 2.0, T.tag(150.0, 0.1): 1.5},
                 "P2": {T.tag(100.0, 0.1): 2.0, T.tag(150.0, 0.1): 1.9}}
    assert T.choose(mae_train, (100.0, 150.0), (0.1,)) == T.tag(150.0, 0.1)
    assert T.choose(mae_train, (100.0,), (0.1,)) == T.tag(100.0, 0.1)      # a grid without 150 cannot pick it


def test_bootstrap_interval_brackets_a_clear_difference_and_straddles_none():
    rng = np.random.default_rng(1)
    site = np.repeat(np.arange(40), 30)
    a = rng.random(len(site))
    clear = pd.DataFrame({"site": site, "a": a, "b": a + 0.5})
    lo, hi = T.boot(clear, "site", 500)
    assert lo < -0.45 and hi < -0.45 + 0.1 and hi < 0
    same = pd.DataFrame({"site": site, "a": a, "b": a + rng.normal(0, 0.2, len(site))})
    lo, hi = T.boot(same, "site", 500)
    assert lo < 0 < hi
