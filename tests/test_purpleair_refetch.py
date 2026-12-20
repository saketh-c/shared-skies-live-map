"""pipeline/purpleair_refetch.py: the quote is built from local files, and
nothing reaches PurpleAir without --spend-points. The API here is a FAKE."""
import importlib.util
import io
import json
import os
import urllib.error

import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
needs_meta = pytest.mark.skipif(
    not os.path.exists(os.path.join(ROOT, "pipeline", "data_pull_cache", "tx_sensors_meta.json")),
    reason="the sensor metadata cache is not committed; the plan needs it")


@pytest.fixture(scope="module")
def rf():
    spec = importlib.util.spec_from_file_location("purpleair_refetch",
                                                  os.path.join(ROOT, "pipeline", "purpleair_refetch.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeAPI:
    """Stands in for urllib.request.urlopen. Serves one row per day asked for."""

    def __init__(self, balance=1000, fail_with=None):
        self.balance, self.fail_with, self.calls, self.keys = balance, fail_with, [], set()

    def __call__(self, req, timeout=None, context=None):
        self.calls.append(req.full_url)
        self.keys.add(req.get_header("X-api-key"))
        if self.fail_with:
            raise urllib.error.HTTPError(req.full_url, self.fail_with, "x", {}, io.BytesIO(b""))
        if "/organization" in req.full_url:
            body = {"remaining_points": self.balance}
        else:
            q = dict(p.split("=") for p in req.full_url.split("?")[1].split("&"))
            fields = q["fields"].replace("%2C", ",").split(",")
            days = range(int(q["start_timestamp"]), int(q["end_timestamp"]), 86400)
            body = {"fields": ["time_stamp"] + fields, "data": [[t] + [1.0] * len(fields) for t in days]}
            # PurpleAir's published rule: 2 points per history request, plus each field's cost per row
            # (single-channel fields 1 point; this fake charges `humidity` 2, the dearer reading)
            self.balance -= 2 + len(body["data"]) * sum(2 if f == "humidity" else 1 for f in fields)
        return io.BytesIO(json.dumps(body).encode())


class _Ctx:
    def __init__(self, fake):
        self.fake = fake

    def __call__(self, req, timeout=None, context=None):
        buf = self.fake(req, timeout, context)

        class R:
            def __enter__(s):
                return buf

            def __exit__(s, *a):
                return False
        return R()


@needs_meta
def test_the_quote_follows_the_published_pricing_and_matches_the_table(rf):
    plan, win = rf.build_plan()
    q = plan["quotes"]["legacy_sensor_days_only"]
    with open(os.path.join(ROOT, "pipeline", "training_table_v4.report.json")) as f:
        dropped = json.load(f)["legacy"]["legacy_rows_dropped"]
    assert q["sensor_days_wanted"] == dropped
    base = 2 * q["requests"]                      # 2 points per history request
    assert q["requests"] == q["sensors"]          # every legacy window fits one request
    # two single-channel fields: 2 points per row. Five fields: 5, or 6 if `humidity` costs 2.
    assert q["points_expected"] == {"atm": {"low": dropped * 2 + base, "high": dropped * 2 + base},
                                    "full": {"low": dropped * 5 + base, "high": dropped * 6 + base}}
    assert q["points_upper_bound"]["atm"]["low"] >= q["points_expected"]["atm"]["low"]
    aug = plan["quotes"]["august_plan_remainder"]
    assert aug["points"]["atm"]["low"] == aug["sensor_days"] * 2 + 2 * aug["requests_at_most"]
    assert aug["points"]["full"]["high"] == aug["sensor_days"] * 6 + 2 * aug["requests_at_most"]
    assert plan["points_per_row"] == {"atm": {"low": 2, "high": 2}, "full": {"low": 5, "high": 6}}
    assert plan["spends_points"] is False
    legacy = win[win.purpose == "legacy"]
    assert (legacy.days_in_window >= legacy.days_wanted).all()
    assert legacy.start.min() >= pd.Timestamp("2025-01-01") and legacy.end.max() <= pd.Timestamp("2026-01-01")


@needs_meta
def test_nothing_is_fetched_without_the_spend_flag(rf, monkeypatch, capsys, tmp_path):
    called = []

    def boom(*a, **k):
        called.append(a)
        raise AssertionError("PurpleAir was called without --spend-points")
    # every route to the network: the opener itself, and each function that uses it
    monkeypatch.setattr(rf.urllib.request, "urlopen", boom)
    for name in ("api_get", "fetch_sensor", "remaining_points", "test_one", "run"):
        monkeypatch.setattr(rf, name, boom)
    monkeypatch.setattr(rf, "PLAN", str(tmp_path / "plan.json"))          # the committed plan files stay untouched
    monkeypatch.setattr(rf, "WINDOWS", str(tmp_path / "windows.csv"))
    monkeypatch.setenv("PURPLEAIR_API_KEY", "SECRET-KEY-VALUE")
    assert rf.main([]) == 0
    assert rf.main(["--test-one"]) == 2
    assert rf.main(["--run", "legacy", "--budget", "1000"]) == 2
    assert rf.main(["--run", "never_refetched", "--fields", "full", "--budget", "1000"]) == 2
    assert called == []
    out = capsys.readouterr()
    assert "SECRET-KEY-VALUE" not in out.out and "SECRET-KEY-VALUE" not in out.err
    assert os.path.exists(tmp_path / "plan.json")


def test_the_guard_can_fail_a_replaced_opener_is_really_used(rf, monkeypatch):
    """The test above is only worth something if replacing urlopen intercepts a
    call. Here a call IS made, and the replacement must see it."""
    seen = []

    def spy(req, timeout=None, context=None):
        seen.append(req.full_url)
        raise urllib.error.HTTPError(req.full_url, 404, "x", {}, io.BytesIO(b""))
    monkeypatch.setattr(rf.urllib.request, "urlopen", spy)
    assert rf.api_get("sensors/1/history", {"average": 1440}, "k") is None
    assert len(seen) == 1 and "api.purpleair.com" in seen[0]


@needs_meta
def test_with_the_flag_the_fetch_functions_are_reached(rf, monkeypatch, tmp_path):
    """The other half of the guard: with --spend-points main() does call them
    (here replaced by a recorder, so nothing leaves the machine)."""
    calls = []
    monkeypatch.setattr(rf, "test_one", lambda *a, **k: calls.append("test_one") or {})
    monkeypatch.setattr(rf, "run", lambda *a, **k: calls.append("run") or {})
    monkeypatch.setattr(rf, "PLAN", str(tmp_path / "plan.json"))
    monkeypatch.setattr(rf, "WINDOWS", str(tmp_path / "windows.csv"))
    assert rf.main(["--test-one", "--spend-points"]) == 0
    assert rf.main(["--run", "legacy", "--budget", "10", "--spend-points"]) == 0
    assert calls == ["test_one", "run"]
    with pytest.raises(SystemExit):
        rf.main(["--run", "legacy", "--spend-points"])          # no budget, no fetch


def test_fetch_is_daily_chunked_and_charged_per_field_value(rf, monkeypatch):
    fake = FakeAPI()
    monkeypatch.setenv("PURPLEAIR_API_KEY", "k")
    df, rows = rf.fetch_sensor(42, "2024-01-01", "2025-06-01", rf.FIELDS["atm"], "k", _Ctx(fake), sleep=0)
    assert rows == (pd.Timestamp("2025-06-01") - pd.Timestamp("2024-01-01")).days
    assert len(fake.calls) == 2 and all("average=1440" in c for c in fake.calls)       # 365-day windows
    assert df["date"].is_unique and df["date"].min() == pd.Timestamp("2024-01-01")
    assert list(df.columns[:3]) == ["time_stamp", "pm2.5_atm_a", "pm2.5_atm_b"]
    assert 1000 - fake.balance == rows * 2 + 2 * 2          # 2 points per row, 2 per request


def test_out_of_points_halts(rf):
    with pytest.raises(rf.OutOfPoints):
        rf.fetch_sensor(42, "2025-01-01", "2025-01-10", rf.FIELDS["atm"], "k", _Ctx(FakeAPI(fail_with=402)), sleep=0)
    with pytest.raises(SystemExit):
        rf.fetch_sensor(42, "2025-01-01", "2025-01-10", rf.FIELDS["atm"], "k", _Ctx(FakeAPI(fail_with=403)), sleep=0)
    df, rows = rf.fetch_sensor(42, "2025-01-01", "2025-01-10", rf.FIELDS["atm"], "k", _Ctx(FakeAPI(fail_with=404)),
                               sleep=0)
    assert df is None and rows == 0


@needs_meta
def test_test_one_measures_the_charge(rf, monkeypatch, tmp_path):
    fake = FakeAPI(balance=5000)
    monkeypatch.setenv("PURPLEAIR_API_KEY", "k")
    monkeypatch.setattr(rf, "TEST_OUT", str(tmp_path / "test.json"))
    monkeypatch.setattr(rf.time, "sleep", lambda s: None)
    out = rf.test_one(days=7, fields_key="full", opener=_Ctx(fake))
    assert out["rows_returned"] == 7 and out["points_by_the_cost_model"] == {"low": 37, "high": 44}
    assert out["points_charged_measured"] == 44 and out["measured_points_per_row"] == 6.0      # humidity cost 2 here
    assert out["cost_model_holds"] is True
    assert fake.keys == {"k"}
