"""The Phase 8 comparison of a candidate bundle's calibration backtest with the
deployed one's (pipeline/validation/promotion_check.py)."""
import json
import os

import numpy as np
import pandas as pd
import pytest

from pipeline.validation import promotion_check as pc


def _backtest(path, err, truth, seed, by_site=None):
    """A backtest results folder whose shipped and raw errors are err (+ noise,
    + by_site[site] if given)."""
    rng = np.random.default_rng(seed)
    rows = []
    for proto in ("P1", "P2"):
        for period in ("train", "test"):
            for site in range(8):
                for day in range(25):
                    t = truth[(proto, period, site, day)]
                    e = err + rng.normal(0, 0.05) + (by_site[site] if by_site else 0.0)
                    rows.append({"site_id": "s%d" % site, "date": "2025-01-%02d" % (day + 1), "protocol": proto,
                                 "period": period, "truth": t, "is_tx": site < 6, "scored": day != 0,
                                 "model": t + 2 * e, "SHIPPED": t + e})
    d = pd.DataFrame(rows)
    os.makedirs(os.path.join(path, "results"))
    d.to_parquet(os.path.join(path, "results", "shipped_preds.parquet"))
    s = d[d["scored"]]
    tables = {}
    for name, g0 in (("tables", s[s["is_tx"]]), ("tables_all_monitors", s)):
        tables[name] = {p: {pr: {col: {"mae": float((g0[(g0["period"] == p) & (g0["protocol"] == pr)][src]
                                                     - g0[(g0["period"] == p) & (g0["protocol"] == pr)]["truth"])
                                                    .abs().mean())}
                                 for col, src in (("SHIPPED", "SHIPPED"), ("M0", "model"))}
                            for pr in ("P1", "P2")} for p in ("train", "test")}
    with open(os.path.join(path, "results", "verify_shipped.json"), "w") as f:
        json.dump(tables, f)


@pytest.fixture
def truth():
    rng = np.random.default_rng(0)
    return {(pr, p, s, d): float(rng.uniform(4, 20)) for pr in ("P1", "P2") for p in ("train", "test")
            for s in range(8) for d in range(25)}


def test_a_closer_candidate_beats_and_a_further_one_does_not(tmp_path, truth):
    _backtest(tmp_path / "prod", 1.0, truth, 1)
    _backtest(tmp_path / "better", 0.6, truth, 2)
    _backtest(tmp_path / "worse", 1.4, truth, 3)
    good = pc.backtest_pair(str(tmp_path / "prod"), str(tmp_path / "better"), n_boot=200)
    bad = pc.backtest_pair(str(tmp_path / "prod"), str(tmp_path / "worse"), n_boot=200)
    for proto in ("P1", "P2"):
        g, b = good[proto]["test_texas_shipped"], bad[proto]["test_texas_shipped"]
        # candidate minus deployed: negative when the candidate is closer to the monitors
        assert g["diff"] == pytest.approx(-0.4, abs=0.05) and g["ci95_resampling_monitors"][1] < 0
        assert g["ties_or_beats"] and not b["ties_or_beats"]
        assert g["monitors"] == 6 and g["monitor_days"] == 6 * 24          # Texas only, scored rows only
        assert g["monitors_where_candidate_closer"] == 6
        assert good[proto]["test_all_monitors_shipped"]["monitors"] == 8
        # the raw model's errors are twice the shipped ones in this construction
        assert good[proto]["test_texas_raw_model"]["diff"] == pytest.approx(2 * g["diff"], rel=1e-9)


def test_a_tie_counts_as_passing(tmp_path, truth):
    _backtest(tmp_path / "prod", 1.0, truth, 1)
    # closer at half the Texas monitors, further at the other half, by the same amount
    _backtest(tmp_path / "same", 1.0, truth, 1, by_site=[0.3, -0.3, 0.3, -0.3, 0.3, -0.3, 0.0, 0.0])
    r = pc.backtest_pair(str(tmp_path / "prod"), str(tmp_path / "same"), n_boot=200)["P1"]["test_texas_shipped"]
    assert r["ci95_resampling_monitors"][0] < 0 < r["ci95_resampling_monitors"][1]
    assert r["ties_or_beats"]


def test_backtests_of_different_monitor_values_are_refused(tmp_path, truth):
    _backtest(tmp_path / "prod", 1.0, truth, 1)
    other = {k: v + 1.0 for k, v in truth.items()}
    _backtest(tmp_path / "cand", 1.0, other, 2)
    with pytest.raises(RuntimeError, match="different monitor values"):
        pc.backtest_pair(str(tmp_path / "prod"), str(tmp_path / "cand"), n_boot=50)


def test_the_tests_criterion_reads_the_commit_and_the_last_summary_line(tmp_path):
    sha = "ab" * 20
    head = "=== 2026-12-20 19:00 pytest at %s (uncommitted source files: 0)\n" % sha
    ok = tmp_path / "ok.log"
    ok.write_text(head + "tests/test_a.py ....\n"
                  "=================== 312 passed, 4 warnings in 201.37s (0:03:21) ===================\n")
    r = pc.tests_summary(str(ok))
    assert r["commit"] == sha and r["uncommitted_source_files"] == 0
    assert r["counts"] == {"passed": 312, "warning": 4} and r["all_passed"]
    bad = tmp_path / "bad.log"
    bad.write_text(head.replace("files: 0", "files: 2") + "=== 1 failed, 311 passed, 1 error in 9.50s ===\n")
    r = pc.tests_summary(str(bad))
    assert r["counts"] == {"failed": 1, "passed": 311, "error": 1} and not r["all_passed"]
    assert r["uncommitted_source_files"] == 2
    assert pc.tests_summary(str(tmp_path / "missing.log")) == {"log": str(tmp_path / "missing.log"),
                                                              "found": False, "all_passed": False}
    no_head = tmp_path / "nohead.log"
    no_head.write_text("=== 5 passed in 1.00s ===\n")
    r = pc.tests_summary(str(no_head))
    assert r["all_passed"] and r["commit"] is None          # promotion_check then refuses it as not this commit


def test_tables_that_disagree_with_verify_shipped_are_refused(tmp_path, truth):
    _backtest(tmp_path / "prod", 1.0, truth, 1)
    _backtest(tmp_path / "cand", 0.8, truth, 2)
    p = tmp_path / "cand" / "results" / "verify_shipped.json"
    v = json.loads(p.read_text())
    v["tables"]["test"]["P2"]["SHIPPED"]["mae"] += 0.01
    p.write_text(json.dumps(v))
    with pytest.raises(RuntimeError, match="verify_shipped"):
        pc.backtest_pair(str(tmp_path / "prod"), str(tmp_path / "cand"), n_boot=50)
