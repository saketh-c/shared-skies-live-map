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


_P = {"atm": {"low": 1, "high": 1}, "full": {"low": 1, "high": 2}}
STUB_PLAN = {"cost_model": "stub", "quotes": {
    "legacy_sensor_days_only": {"sensor_days_wanted": 1, "sensors": 1, "points_expected": _P, "points_upper_bound": _P},
    "august_plan_remainder": {"sensors": 1, "sensor_days": 1, "points": _P},
    "sensors_never_refetched_local_list": {"sensors": 1, "of_them_in_texas": 1, "sensor_days_already_in_table": 1,
                                           "sensor_days_upper_bound": 1, "points_expected_at_least": _P,
                                           "points_upper_bound": _P}}}


def _windows(rows):
    """A plan's window table for the fake runs: (purpose, sensor, start, days)."""
    return pd.DataFrame([{"purpose": p, "sensor_id": sid, "start": pd.Timestamp(t0),
                          "end": pd.Timestamp(t0) + pd.Timedelta(days=n), "days_wanted": n, "days_in_window": n}
                         for p, sid, t0, n in rows])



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


def test_nothing_is_fetched_without_the_spend_flag(rf, monkeypatch, capsys, tmp_path):
    called = []

    def boom(*a, **k):
        called.append(a)
        raise AssertionError("PurpleAir was called without --spend-points")
    # every route to the network: the opener itself, and each function that uses it
    monkeypatch.setattr(rf.urllib.request, "urlopen", boom)
    for name in ("api_get", "fetch_sensor", "remaining_points", "test_one", "run"):
        monkeypatch.setattr(rf, name, boom)
    # a stub plan, so this guard runs on a fresh clone too (the real plan needs an uncommitted cache)
    monkeypatch.setattr(rf, "write_plan", lambda: (STUB_PLAN, None))
    monkeypatch.setattr(rf, "_key", boom)                                   # the key must not even be read
    monkeypatch.setenv("PURPLEAIR_API_KEY", "SECRET-KEY-VALUE")
    assert rf.main([]) == 0
    assert rf.main(["--test-one"]) == 2
    assert rf.main(["--run", "legacy", "--budget", "1000"]) == 2
    assert rf.main(["--run", "never_refetched", "--fields", "full", "--budget", "1000"]) == 2
    assert called == []
    out = capsys.readouterr()
    assert "SECRET-KEY-VALUE" not in out.out and "SECRET-KEY-VALUE" not in out.err


@needs_meta
def test_printing_the_quote_writes_only_the_plan_files(rf, monkeypatch, tmp_path):
    monkeypatch.setattr(rf, "PLAN", str(tmp_path / "plan.json"))            # the committed plan files stay untouched
    monkeypatch.setattr(rf, "WINDOWS", str(tmp_path / "windows.csv"))
    assert rf.main([]) == 0
    plan = json.load(open(tmp_path / "plan.json"))
    ov = plan["overlap_between_the_two_quotes"]
    # the two quotes are not additive, and the plan says by how much
    assert 0 < ov["legacy_sensor_days_wanted_inside"] <= plan["quotes"]["legacy_sensor_days_only"]["sensor_days_wanted"]
    assert (ov["legacy_sensor_days_wanted_inside"] + ov["legacy_sensor_days_wanted_not_covered"]
            == plan["quotes"]["legacy_sensor_days_only"]["sensor_days_wanted"])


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


def test_with_the_flag_the_fetch_functions_are_reached(rf, monkeypatch, tmp_path):
    """The other half of the guard: with --spend-points main() does call them
    (here replaced by a recorder, so nothing leaves the machine)."""
    calls = []
    monkeypatch.setattr(rf, "test_one", lambda *a, **k: calls.append(("test_one", k.get("fields_key"))) or {})
    monkeypatch.setattr(rf, "run", lambda purpose, fields, budget: calls.append(("run", fields)) or {})
    monkeypatch.setattr(rf, "write_plan", lambda: (STUB_PLAN, None))
    assert rf.main(["--test-one", "--spend-points"]) == 0
    assert rf.main(["--run", "legacy", "--budget", "10", "--spend-points"]) == 0
    # the one-sensor test asks for all five fields (the only way to learn what `humidity` costs);
    # a bulk run defaults to the two cheap ones
    assert calls == [("test_one", "full"), ("run", "atm")]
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


class FlakyAPI(FakeAPI):
    """Refuses (HTTP 400) the Nth history request of chosen sensors, after charging nothing for it."""

    def __init__(self, refuse_request=None, **kw):
        super().__init__(**kw)
        self.refuse_request, self.seen = refuse_request or {}, {}

    def __call__(self, req, timeout=None, context=None):
        if "/history" in req.full_url:
            sid = int(req.full_url.split("/sensors/")[1].split("/")[0])
            self.seen[sid] = self.seen.get(sid, 0) + 1
            if self.refuse_request.get(sid) == self.seen[sid]:
                self.calls.append(req.full_url)
                raise urllib.error.HTTPError(req.full_url, 400, "x", {}, io.BytesIO(b""))
        return super().__call__(req, timeout, context)


def _run(rf, monkeypatch, tmp_path, windows, fake, purpose="never_refetched", budget=10 ** 9, fields="atm"):
    monkeypatch.setenv("PURPLEAIR_API_KEY", "k")
    monkeypatch.setattr(rf, "OUT_DIR", str(tmp_path / "out"))
    monkeypatch.setattr(rf, "build_plan", lambda: ({}, windows))
    return rf.run(purpose, fields, budget, opener=_Ctx(fake), sleep=0)


def test_requests_already_paid_for_are_counted_and_kept_when_a_later_one_is_refused(rf, monkeypatch, tmp_path):
    # sensor 1 needs three requests (800 days) and its third is refused; sensor 2 is fine
    win = _windows([("never_refetched", 1, "2023-01-01", 800), ("never_refetched", 2, "2025-01-01", 100)])
    fake = FlakyAPI(refuse_request={1: 3}, balance=10 ** 6)
    out = _run(rf, monkeypatch, tmp_path, win, fake)
    charged = 10 ** 6 - fake.balance
    assert charged == (730 * 2 + 2 * 2) + (100 * 2 + 2)            # what the fake really took
    assert out["points_by_the_cost_model"] >= charged               # the tool's count is never below it
    assert out["sensors_fetched"] == 1 and out["sensors_refused_or_incomplete"] == 1
    d = tmp_path / "out" / "atm"
    part = pd.read_parquet(d / "never_refetched_1.parquet.partial")
    assert len(part) == 730                                         # the paid rows were not thrown away
    assert (d / "never_refetched_1.parquet.refused.json").exists() and not (d / "never_refetched_1.parquet").exists()
    # a second run does not pay for the refused sensor again
    n_calls = len(fake.calls)
    out2 = _run(rf, monkeypatch, tmp_path, win, fake)
    assert len(fake.calls) == n_calls and out2["points_by_the_cost_model"] == 0


def test_the_budget_is_a_total_over_runs(rf, monkeypatch, tmp_path):
    win = _windows([("never_refetched", i, "2025-01-01", 100) for i in (1, 2, 3)])
    fake = FakeAPI(balance=10 ** 6)
    one = 100 * 2 + 2
    out = _run(rf, monkeypatch, tmp_path, win, fake, budget=2 * one + 50)
    assert out["sensors_fetched"] == 2
    out2 = _run(rf, monkeypatch, tmp_path, win, fake, budget=2 * one + 50)      # the same budget again
    assert out2["sensors_fetched"] == 0                                         # nothing left of it
    assert 10 ** 6 - fake.balance == 2 * one
    assert rf.read_ledger()["points_by_the_cost_model"] == 2 * one
    out3 = _run(rf, monkeypatch, tmp_path, win, fake, budget=3 * one)
    assert out3["sensors_fetched"] == 1 and out3["points_by_the_cost_model_all_runs"] == 3 * one


def test_a_legacy_run_does_not_buy_days_a_never_refetched_file_already_holds(rf, monkeypatch, tmp_path):
    win = _windows([("never_refetched", 7, "2024-01-01", 300), ("legacy", 7, "2024-03-01", 60),
                    ("legacy", 8, "2024-03-01", 60)])
    fake = FakeAPI(balance=10 ** 6)
    _run(rf, monkeypatch, tmp_path, win, fake, purpose="never_refetched")
    before = len(fake.calls)
    out = _run(rf, monkeypatch, tmp_path, win, fake, purpose="legacy")
    assert out["sensors_fetched"] == 1                              # sensor 8 only
    assert len(fake.calls) == before + 1 and "/sensors/8/" in fake.calls[-1]
