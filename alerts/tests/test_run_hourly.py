"""End-to-end tests of the hourly engine on a throwaway database.

Each test runs on SQLite, and again on Postgres when TEST_DATABASE_URL is set (a fresh schema
per test). No network: PurpleAir is skipped (readings are written to sensor_hourly directly), the weather
frames are passed in empty, there is no ANTHROPIC_API_KEY (so the fixed templates are used) and
ALERTS_DRY_RUN stays on (so emails are only printed). GITHUB_ACTIONS is unset too, so the printed
emails and the log look the same in GitHub's CI (which sets it for every step) as on a laptop,
except in the tests of what the public GitHub Actions log shows, which set it on purpose. The ZIP
index and sensor list are the real committed files.
"""
from __future__ import annotations

import inspect
import json
import math
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit

import numpy as np
import pandas as pd
import pytest

from alerts import config as C
from alerts import crypto
from alerts import db as dbm
from alerts import emailer
from alerts import features as F
from alerts import purpleair as pa
from alerts import run_hourly as R
from alerts import weather as W

RUN_AT = datetime(2026, 12, 21, 15, 5, tzinfo=timezone.utc)      # the run's clock time
H0 = int(RUN_AT.timestamp()) // 3600 * 3600 - 3600                # its latest complete hour
CLOCK = H0 + 3600 + 420                                            # run_at(H0)'s clock time, in UNIX seconds
DAY = 86400
TEST_ZIP = "75212"
LOW_CF1 = 5.0           # corrected to about 4 µg/m³ at 50% RH
ORANGE_CF1 = 70.0       # about 38 µg/m³: NowCast orange (USG)
NEAR_CF1 = 57.4         # about 31.5 µg/m³: below orange, where the fake model says 0.9
NAN = float("nan")


def cf1_for(pm25: float, rh: float = 50.0) -> float:
    return (pm25 - C.CORR_INTERCEPT - C.CORR_RH * rh) / C.CORR_SLOPE


class FakeBooster:
    """Stands in for LightGBM: a high score when the NowCast is above 30."""
    def predict(self, X):
        return np.where(X["nowcast"].to_numpy(dtype=float) > 30.0, 0.9, 0.02)


class Identity:
    def predict(self, x):
        return np.asarray(x, dtype=float)


def fake_model():
    return {"model": "forecast_v1", "threshold": 0.5, "features": list(F.FEATURES)}, FakeBooster(), Identity()


PG_URL = os.environ.get("TEST_DATABASE_URL", "").strip()


@pytest.fixture(params=["sqlite", "postgres"])
def database_url(request, tmp_path):
    """A fresh SQLite file, or (when TEST_DATABASE_URL is set) a fresh Postgres schema that is
    dropped afterwards, as in test_db.py."""
    if request.param == "sqlite":
        yield f"sqlite:///{tmp_path}/alerts.db"
        return
    if not PG_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    import psycopg
    schema = "alerts_test_" + uuid.uuid4().hex[:12]
    with psycopg.connect(PG_URL, autocommit=True) as admin:
        admin.execute(f'CREATE SCHEMA "{schema}"')
    sep = "&" if "?" in PG_URL else "?"
    try:
        yield f"{PG_URL}{sep}options=-csearch_path%3D{schema}"
    finally:
        with psycopg.connect(PG_URL, autocommit=True) as admin:
            admin.execute(f'DROP SCHEMA "{schema}" CASCADE')


@pytest.fixture
def env(database_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", database_url)
    from cryptography.fernet import Fernet
    monkeypatch.setenv("EMAIL_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("EMAIL_HASH_PEPPER", "test-pepper")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://example.org")
    for name in ("ANTHROPIC_API_KEY", "ALERTS_DRY_RUN", "ALERTS_SEND_TO_SUBSCRIBERS", "RESEND_API_KEY",
                 "ALERTS_TEST_INBOX", "ALERTS_API_BASE_URL", "PURPLEAIR_API_KEY", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(R, "load_model", fake_model)
    return database_url


@pytest.fixture
def static():
    return R.load_static()


def target_sensor(static) -> int:
    return R.zip_sensors(static["zip_index"]["zips"][TEST_ZIP])[0]


def zips_using(static, sensor: int) -> set[str]:
    return {zc for zc, z in static["zip_index"]["zips"].items() if sensor in R.zip_sensors(z)}


def write_hours(static, hours: list[int], target_cf1: dict[int, float]) -> None:
    """Readings for every sensor the job reads: LOW_CF1 everywhere, except the target sensor,
    which gets target_cf1[hour] (or LOW_CF1)."""
    target = target_sensor(static)
    rows = []
    for s in R.fetch_set(static):
        for h in hours:
            v = target_cf1.get(h, LOW_CF1) if s == target else LOW_CF1
            rows.append({"sensor_index": s, "time_utc": h, "pm25_cf_1_a": v, "pm25_cf_1_b": v, "humidity": 50.0})
    with dbm.connect() as db:
        db.init()
        db.upsert_sensor_hourly(rows)


def subscribe(email: str, zips: list[dict], level: str, language: str, confirmed: bool = True) -> dict:
    with dbm.connect() as db:
        db.init()
        sid = db.add_subscription({
            "email_enc": crypto.encrypt_email(email), "email_hash": crypto.email_hash(email), "zips": zips,
            "language": language, "level": level, "is_adult": True, "confirmed": confirmed,
            "confirm_token": crypto.new_token(), "unsubscribe_token": crypto.new_token()})
        return db._one("SELECT * FROM subscriptions WHERE id = ?", (sid,))


def rows(sql: str, params=()) -> list[dict]:
    with dbm.connect() as db:
        return db._all(sql, params)


def run_at(hour_utc: int) -> dict:
    """One hourly run whose latest complete hour is hour_utc."""
    return R.run(now=datetime.fromtimestamp(hour_utc + 3600 + 420, timezone.utc), skip_fetch=True,
                 weather_frames={})


def set_times(sub_id: int, updated_at: int, created_at: int | None = None) -> None:
    """Set a subscription's updated_at (and created_at) to these UNIX times."""
    fields = {"updated_at": R.iso(updated_at)}
    if created_at is not None:
        fields["created_at"] = R.iso(created_at)
    with dbm.connect() as db:
        db.update_subscription(sub_id, fields)


def own_lines(out: str) -> list[str]:
    """The lines run_hourly.log printed: each starts with the time, as "[15:05:12] ". (A printed
    email's lines start otherwise.)"""
    return [line for line in out.splitlines() if re.match(r"\[\d\d:\d\d:\d\d\] ", line)]


def assert_no_subscriber_data(lines: list[str], *secrets: str) -> None:
    """None of these log lines holds an address, a masked address (n***@g***.com) or a secret."""
    for line in lines:
        assert "@" not in line and "***" not in line, line
        for secret in secrets:
            assert str(secret) not in line, line


# ── Pure helpers ─────────────────────────────────────────────────────────────
def test_decide_rules():
    st = {"fresh": [1], "nowcast_max": 20.0, "prob_max": 0.1}
    assert R.decide(st, 0.5) is None
    assert R.decide({**st, "prob_max": 0.6}, 0.5) == {"level": "orange", "kind": "forecast"}
    assert R.decide({**st, "nowcast_max": 35.5}, 0.5) == {"level": "orange", "kind": "sensor_first"}
    assert R.decide({**st, "nowcast_max": 55.5}, 0.5) == {"level": "red", "kind": "sensor_first"}
    assert R.decide({**st, "nowcast_max": 125.5}, 0.5) == {"level": "purple", "kind": "sensor_first"}
    assert R.decide({**st, "fresh": [], "nowcast_max": 90.0}, 0.5) is None        # no fresh sensor, no alert
    assert R.decide({**st, "prob_max": 0.99}, float("inf")) is None                # no model: no forecast alert


def test_recipients_by_level_and_confirmation():
    subs = [{"id": 1, "confirmed": True, "level": "sensitive", "language": "en",
             "zips": [{"zip": "75212", "label": "Home"}]},
            {"id": 2, "confirmed": True, "level": "everyone", "language": "both",
             "zips": [{"zip": "75212", "label": None}]},
            {"id": 3, "confirmed": False, "level": "sensitive", "language": "en",
             "zips": [{"zip": "75212", "label": None}]},
            {"id": 4, "confirmed": True, "level": "sensitive", "language": "es",
             "zips": [{"zip": "75201", "label": None}]}]
    assert [s["id"] for s in R.recipients(subs, "75212", "orange")] == [1]
    assert [s["id"] for s in R.recipients(subs, "75212", "red")] == [1, 2]
    assert R.recipients(subs, "75212", "red")[0]["zip_label"] == "Home"


def readable_sub(sub_id: int, level: str = "everyone", **changes) -> dict:
    """A confirmed subscription to TEST_ZIP, as db.confirmed_subscriptions returns it."""
    return {"id": sub_id, "confirmed": True, "level": level, "language": "en", "email_enc": f"enc-{sub_id}",
            "unsubscribe_token": f"UnsubToken{sub_id}", "confirm_token": f"ConfirmToken{sub_id}",
            "zips": [{"zip": TEST_ZIP, "label": None}], **changes}


def without(sub: dict, key: str) -> dict:
    return {k: v for k, v in sub.items() if k != key}


UNREADABLE = {                       # each a confirmed subscription that cannot be read
    "zips not JSON": readable_sub(9001, zips='[{"zip": "75212"'),     # the db hands back unparsable JSON as text
    "zips missing": without(readable_sub(9001), "zips"),
    "zips an object": readable_sub(9001, zips={"zip": TEST_ZIP}),
    "a ZIP as plain text": readable_sub(9001, zips=[TEST_ZIP]),
    "an entry without a zip": readable_sub(9001, zips=[{"label": "Home"}]),
    "a ZIP as a number": readable_sub(9001, zips=[{"zip": 75212, "label": None}]),
    "no level": without(readable_sub(9001), "level"),
    "an unknown level": readable_sub(9001, level="all"),
    "no language": without(readable_sub(9001), "language"),
    "an unknown language": readable_sub(9001, language="fr"),
    "not a mapping": [TEST_ZIP, "bad.row@example.com"],
}


@pytest.mark.parametrize("case", list(UNREADABLE))
def test_a_subscription_that_cannot_be_read_is_skipped_with_one_log_line(case, capsys):
    bad = UNREADABLE[case]
    subs = [readable_sub(1, level="sensitive"), bad, readable_sub(2)]
    assert [s["id"] for s in R.recipients(subs, TEST_ZIP, "red")] == [1, 2]       # everyone else still gets it
    lines = own_lines(capsys.readouterr().out)
    assert len(lines) == 1 and lines[0].endswith(f"] {TEST_ZIP}: skipped a subscription that could not be read")
    assert_no_subscriber_data(lines, "9001", "UnsubToken", "ConfirmToken", "enc-")
    assert [s["id"] for s in R.recipients(subs, TEST_ZIP, "orange")] == [1]       # the level rule still holds


def test_recipients_pass_over_other_zips_quietly_and_drop_a_label_that_is_not_text(capsys):
    # Another ZIP's subscriber is not this ZIP's concern, even with an unknown language.
    other = readable_sub(3, language="fr", zips=[{"zip": "75201", "label": None}])
    odd_label = readable_sub(4, zips=[{"zip": TEST_ZIP, "label": ["Home"]}])
    got = R.recipients([other, odd_label], TEST_ZIP, "red")
    assert [(s["id"], s["zip_label"]) for s in got] == [(4, None)]                # still emailed, without a label
    assert own_lines(capsys.readouterr().out) == []


def test_fetch_set_covers_every_zip_sensor(static):
    fs = set(R.fetch_set(static))
    for z in static["zip_index"]["zips"].values():
        assert set(R.zip_sensors(z)) <= fs


# ── The hourly run ───────────────────────────────────────────────────────────
def break_a_channel(sensor: int, hours: list[int], a: float = 20.0, b: float | None = 0.0) -> None:
    with dbm.connect() as db:
        db.upsert_sensor_hourly([{"sensor_index": sensor, "time_utc": h, "pm25_cf_1_a": a, "pm25_cf_1_b": b,
                                  "humidity": 50.0} for h in hours])


def test_the_log_names_the_sensors_with_a_broken_channel(env, static, capsys):
    target = target_sensor(static)
    others = [s for s in R.core_sensors(static) if s != target]
    week = [H0 - 3600 * k for k in range(C.SENSOR_HOURLY_KEEP_DAYS * 24)]
    write_hours(static, week, {})
    break_a_channel(target, week[:30])                              # dead when the air is not clean
    break_a_channel(others[0], week[:C.NOT_CLEAN_MIN_HOURS], b=None)   # the channel is missing
    break_a_channel(others[1], week[:C.NOT_CLEAN_MIN_HOURS - 1])    # too few hours to judge
    break_a_channel(others[2], week[:15])                           # half of its 30 hours pass
    break_a_channel(others[2], week[15:30], b=20.0)
    neighbor = min(set(R.fetch_set(static)) - set(R.core_sensors(static)))
    break_a_channel(neighbor, week[:30])                            # no ZIP code uses it, so it is not named
    break_a_channel(others[3], week[-12:])                          # the oldest hours of the week count too
    break_a_channel(others[3], week[:12], a=10.0)
    summary = run_at(H0)
    lines = [line for line in own_lines(capsys.readouterr().out) if "broken sensors" in line]
    named = {target: "0 of 30", others[0]: f"0 of {C.NOT_CLEAN_MIN_HOURS}", others[3]: "0 of 24"}
    assert len(lines) == 1 and lines[0].endswith(
        "in alerts/README.md): " + ", ".join(f"{s} ({named[s]} hours passed)" for s in sorted(named)))
    assert "### When a sensor breaks" in (C.ROOT / "README.md").read_text()
    # What the line is about: these sensors' ZIP codes have no reading, unless they have another sensor.
    assert summary["no_data"] >= len([z for z in zips_using(static, target)
                                      if R.zip_sensors(static["zip_index"]["zips"][z]) == [target]])


def test_without_a_broken_sensor_the_log_says_nothing_about_one(env, static, capsys):
    write_hours(static, [H0 - 3600 * k for k in range(60)], {H0 - 3600 * k: 80.0 for k in range(40)})
    run_at(H0)
    assert "broken sensors" not in capsys.readouterr().out


def test_a_failing_check_for_broken_sensors_stops_nothing(env, static, monkeypatch, capsys):
    write_hours(static, [H0 - 3600 * k for k in range(12)], {H0: 80.0, H0 - 3600: 80.0, H0 - 7200: 80.0})
    monkeypatch.setattr(R, "failing_sensors", lambda *a: 1 / 0)
    summary = run_at(H0)
    assert "] the check for broken sensors failed (ZeroDivisionError)" in capsys.readouterr().out
    assert summary["alerts"] and not summary["errors"]
    assert len(rows("SELECT * FROM alert_status")) == len(static["zip_index"]["zips"])


def test_orange_alert_cooldown_rerun_and_improving(env, static, capsys):
    target = target_sensor(static)
    affected = zips_using(static, target)
    assert TEST_ZIP in affected
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)] + [H0 + k * 3600 for k in range(1, 4)]
    high = {h: ORANGE_CF1 for h in hours if h <= H0 + 3600}           # orange through H0+1h, clean after
    write_hours(static, hours, high)
    sensitive = subscribe("sensitive.person@example.com", [{"zip": TEST_ZIP, "label": "Home"}], "sensitive", "both")
    subscribe("everyone.person@example.com", [{"zip": TEST_ZIP, "label": None}], "everyone", "en")
    subscribe("unconfirmed.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en",
              confirmed=False)

    # Hour H0: an orange sensor-first alert for every ZIP that uses the target sensor.
    summary = run_at(H0)
    assert {a["zip"] for a in summary["alerts"]} == affected
    assert all(a == {"zip": a["zip"], "level": "orange", "kind": "sensor_first"} for a in summary["alerts"])
    assert summary["emails"] == {"dry_run": 1, "sent": 0, "blocked_not_test_inbox": 0, "error": 0}
    alerts = rows("SELECT * FROM alerts ORDER BY id")
    assert len(alerts) == len(affected) and {a["hour_utc"] for a in alerts} == {H0}
    sends = rows("SELECT * FROM sends")
    assert [(s["subscription_id"], s["status"]) for s in sends] == [(sensitive["id"], "dry_run")]
    msgs = rows("SELECT * FROM alert_messages")
    assert len(msgs) == 1 and msgs[0]["zip"] == TEST_ZIP and msgs[0]["used"] == "template"
    assert msgs[0]["reasons"] == ["no_api_key"]
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "s***@e***.com" in out
    assert "sensitive.person@example.com" not in out and "everyone.person" not in out
    assert "token=***" in out                                          # unsubscribe token redacted in logs

    status = rows("SELECT * FROM alert_status")
    assert len(status) == len(static["zip_index"]["zips"])
    payload = next(r["payload"] for r in status if r["zip"] == TEST_ZIP)
    assert payload["status"] == "ok" and payload["category"] == "usg"
    assert payload["active_alert"]["level"] == "orange"
    assert payload["nowcast"] == pytest.approx(0.524 * ORANGE_CF1 - 0.0862 * 50 + 5.75, abs=0.05)

    # The same hour again: nothing new (the (zip, level, hour) key is unique).
    run_at(H0)
    assert len(rows("SELECT * FROM alerts")) == len(affected)
    assert len(rows("SELECT * FROM sends")) == 1

    # Hour H0+1: still orange, but in the 6-hour cooldown.
    assert run_at(H0 + 3600)["alerts"] == []
    # Hour H0+2: the NowCast is below orange for one hour only: no improving note yet.
    s2 = run_at(H0 + 2 * 3600)
    assert s2["alerts"] == [] and s2["improving"] == []
    # Hour H0+3: two clean hours after the alert: one improving note per ZIP, once.
    s3 = run_at(H0 + 3 * 3600)
    assert set(s3["improving"]) == affected
    imp = rows("SELECT * FROM alerts WHERE level = 'improving'")
    assert len(imp) == len(affected) and {a["kind"] for a in imp} == {"improving"}
    assert len(rows("SELECT * FROM sends")) == 2                       # the sensitive subscriber again
    last_msg = rows("SELECT * FROM alert_messages ORDER BY id DESC LIMIT 1")[0]
    assert last_msg["kind"] == "improving"
    payload = rows("SELECT payload FROM alert_status WHERE zip = ?", (TEST_ZIP,))[0]["payload"]
    assert payload["active_alert"] is None
    assert run_at(H0 + 3 * 3600)["improving"] == []                   # never twice


def test_forecast_alert_and_red_escalation(env, static, capsys):
    target = target_sensor(static)
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)] + [H0 + 3600]
    write_hours(static, hours, {h: NEAR_CF1 for h in hours if h <= H0} | {H0 + 3600: cf1_for(120.0)})
    subscribe("everyone.person@example.com", [{"zip": TEST_ZIP, "label": None}], "everyone", "en")

    summary = run_at(H0)
    got = {a["zip"]: a for a in summary["alerts"]}
    assert got[TEST_ZIP] == {"zip": TEST_ZIP, "level": "orange", "kind": "forecast"}
    assert rows("SELECT * FROM sends") == []                           # orange goes to "sensitive" only
    fc = rows("SELECT * FROM forecasts WHERE sensor_index = ?", (target,))
    assert fc and fc[0]["prob"] == pytest.approx(0.9) and fc[0]["model_version"] == "forecast_v1"

    # One hour later a reading of 120 lifts the NowCast to red (about 76): a red alert is not
    # blocked by the orange cooldown.
    s1 = run_at(H0 + 3600)
    assert {"zip": TEST_ZIP, "level": "red", "kind": "sensor_first"} in s1["alerts"]
    sends = rows("SELECT * FROM sends")
    assert len(sends) == 1 and sends[0]["status"] == "dry_run"


# ── The pause after an alert ─────────────────────────────────────────────────
def pause_case(past: list[tuple], level: str, kind: str, nowcast: float | None) -> bool:
    """Whether the pause holds back an alert now, after `past`: (hours ago, level, NowCast then), oldest
    first. The level "chance" is a forecast alert."""
    with dbm.connect() as db:
        db.init()
        for ago, lvl, nc in past:
            stored = {"chance": ("orange", "forecast"), "improving": ("improving", "improving")}.get(
                lvl, (lvl, "sensor_first"))
            assert db.insert_alert(TEST_ZIP, stored[0], H0 - ago * 3600, stored[1], {"nowcast_max": nc}) is not None
        return R.pause(db, TEST_ZIP, {"level": level, "kind": kind}, R.severity(level, kind, nowcast), H0)[0]


@pytest.mark.parametrize("past, level, kind, nowcast, held", [
    ([], "orange", "forecast", 20.0, False),
    # An alert at least as serious in the last 6 hours holds the next one back, and no longer.
    ([(1, "orange", 40.0)], "orange", "sensor_first", 45.0, True),
    ([(5, "orange", 40.0)], "orange", "sensor_first", 45.0, True),
    ([(6, "orange", 40.0)], "orange", "sensor_first", 45.0, False),
    ([(2, "red", 60.0)], "orange", "sensor_first", 45.0, True),
    ([(5, "red", 60.0), (3, "orange", 40.0)], "red", "sensor_first", 60.0, True),
    ([(1, "orange", 40.0)], "orange", "forecast", 30.0, True),
    ([(1, "chance", 25.0)], "orange", "forecast", 30.0, True),
    ([(6, "chance", 25.0)], "orange", "forecast", 30.0, False),
    # Air that got worse than the alert said is never held back: orange now after only a chance of it,
    # and up to Hazardous.
    ([(1, "chance", 25.0)], "orange", "sensor_first", 36.0, False),
    ([(3, "chance", 25.0), (2, "orange", 36.0)], "orange", "sensor_first", 40.0, True),
    ([(1, "orange", 40.0)], "red", "sensor_first", 60.0, False),
    ([(1, "red", 60.0)], "purple", "sensor_first", 130.0, False),
    ([(1, "purple", 130.0)], "purple", "sensor_first", 180.0, True),
    ([(1, "purple", 225.4)], "purple", "sensor_first", 225.5, False),
    ([(1, "purple", 300.0)], "purple", "sensor_first", 400.0, True),
    ([(3, "purple", 300.0), (1, "orange", 40.0)], "red", "sensor_first", 60.0, True),
    # After the note that it is over, a sensor that shows bad air starts a new alert; a forecast waits.
    ([(4, "orange", 40.0), (1, "improving", 20.0)], "orange", "sensor_first", 36.0, False),
    ([(4, "red", 60.0), (1, "improving", 20.0)], "orange", "sensor_first", 36.0, False),
    ([(4, "orange", 40.0), (1, "improving", 20.0)], "orange", "forecast", 30.0, True),
    ([(4, "chance", 25.0), (1, "improving", 20.0)], "orange", "forecast", 30.0, True),
    ([(5, "orange", 40.0), (3, "improving", 20.0), (1, "orange", 36.0)], "orange", "sensor_first", 37.0, True),
])
def test_what_the_six_hour_pause_holds_back(env, past, level, kind, nowcast, held):
    assert pause_case(past, level, kind, nowcast) is held


def addressed(out: str) -> list[tuple[str, str]]:
    """(masked address, subject) of every email a dry run printed, in order."""
    return re.findall(r"  to:      (\S+)\n  subject: (.+)\n", out)


def test_bad_air_after_the_all_clear_is_a_new_alert_at_once(env, static, capsys):
    """Orange, then two clean hours and the note that the alert is over, then a sensor reads orange
    again, 3 hours after the first alert: people were just told that they can be active outside."""
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)] + [H0 + k * 3600 for k in (1, 2, 3, 4)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours if h <= H0} | {H0 + 3 * 3600: cf1_for(80.0),
                                                                            H0 + 4 * 3600: cf1_for(60.0)})
    subscribe("only.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en")
    seen = []
    for k in range(5):
        run_at(H0 + k * 3600)
        seen.append([subject for _, subject in addressed(capsys.readouterr().out)])
    assert seen == [["West Dallas: orange air now (9 AM)"], [], ["West Dallas: air alert is over (11 AM)"],
                    ["West Dallas: orange air now (noon)"], []]


def test_an_all_clear_and_a_new_alert_in_the_same_hour_leave_the_alert_open(env):
    """A rerun can read a value that was missing before: the note went out, then the alert."""
    st = {"nowcast_max": 10.0, "nowcast_prev_max": 11.0}
    with dbm.connect() as db:
        db.init()
        db.insert_alert(TEST_ZIP, "orange", H0 - 3 * 3600, "sensor_first", {"nowcast_max": 40.0})
        db.insert_alert(TEST_ZIP, "improving", H0, "improving", {"nowcast_max": 10.0})
        assert R.open_alert(db, TEST_ZIP) is None and R.active_alert(db, TEST_ZIP, H0) is None
        second = db.insert_alert(TEST_ZIP, "orange", H0, "sensor_first", {"nowcast_max": 36.0})
        assert R.open_alert(db, TEST_ZIP)["id"] == second and R.active_alert(db, TEST_ZIP, H0)["level"] == "orange"
        assert R.improving_due(db, TEST_ZIP, st, H0 + 2 * 3600) == {
            "level": "orange", "since_utc": H0 + 2 * 3600, "first_hour_utc": H0, "first_id": second,
            "sensor_first": True}


def test_who_confirms_during_an_alert_gets_it_once_and_the_all_clear_is_only_for_those_told(env, static, capsys):
    """A smoky day is when people sign up. The alert went out before they confirmed, so the next hour
    sends them the air now; without it, the first email they ever get would say that an alert is over."""
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)] + [H0 + k * 3600 for k in range(1, 5)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours if h <= H0 + 2 * 3600})
    here = [{"zip": TEST_ZIP, "label": None}]
    early = subscribe("early.person@example.com", here, "sensitive", "en")
    run_at(H0)
    assert addressed(capsys.readouterr().out) == [("e***@e***.com", "West Dallas: orange air now (9 AM)")]
    late = subscribe("late.person@example.com", here, "sensitive", "en")
    subscribe("red.only@example.com", here, "everyone", "en")           # orange is not for this one, then or now
    summary = run_at(H0 + 3600)
    assert summary["alerts"] == []                                      # no new alert: the pause holds
    assert addressed(capsys.readouterr().out) == [("l***@e***.com", "West Dallas: orange air now (10 AM)")]
    run_at(H0 + 2 * 3600)
    assert addressed(capsys.readouterr().out) == []                     # each of them once
    run_at(H0 + 3 * 3600)
    subscribe("after.person@example.com", here, "sensitive", "en")      # confirmed once the air was clean again
    assert TEST_ZIP in run_at(H0 + 4 * 3600)["improving"]
    assert addressed(capsys.readouterr().out) == [("e***@e***.com", "West Dallas: air alert is over (1 PM)"),
                                                  ("l***@e***.com", "West Dallas: air alert is over (1 PM)")]
    [alert] = rows("SELECT * FROM alerts WHERE zip = ? AND level = 'orange'", (TEST_ZIP,))
    told = rows("SELECT subscription_id FROM sends WHERE alert_id = ? ORDER BY id", (alert["id"],))
    assert [r["subscription_id"] for r in told] == [early["id"], late["id"]]


def test_a_forecast_during_the_pause_after_an_all_clear_is_sent_to_nobody(env, static, capsys):
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)] + [H0 + k * 3600 for k in (1, 2, 3)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours if h <= H0} | {H0 + 3 * 3600: cf1_for(52.0)})
    here = [{"zip": TEST_ZIP, "label": None}]
    subscribe("only.person@example.com", here, "sensitive", "en")
    for k in range(3):
        run_at(H0 + k * 3600)
    subscribe("late.person@example.com", here, "sensitive", "en")
    capsys.readouterr()
    run_at(H0 + 3 * 3600)                                               # NowCast about 32: a forecast, not orange yet
    [forecast] = rows("SELECT * FROM forecasts WHERE time_utc = ? AND sensor_index = ?",
                      (H0 + 3 * 3600, target_sensor(static)))
    assert forecast["prob"] == pytest.approx(0.9) and forecast["nowcast"] < C.LEVEL1
    assert addressed(capsys.readouterr().out) == []


def test_an_email_that_failed_is_tried_again_the_next_hour(env, static, monkeypatch, capsys):
    """Resend's free plan takes 100 emails a day. Whoever was refused gets the air now an hour later,
    nobody gets an email twice, and the run that failed them says why without naming them."""
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)] + [H0 + 3600, H0 + 2 * 3600]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    here = [{"zip": TEST_ZIP, "label": None}]
    people = [subscribe(f"p{k}.person@example.com", here, "sensitive", "en") for k in range(3)]
    handed, full = [], [True]

    def send(to, subject, html, text, headers=None):
        handed.append((to[:2], subject))
        if full[0] and to != "p0.person@example.com":
            return {"status": "error", "id": None,
                    "error": "resend 429 daily_quota_exceeded: You (p***@e***.com) have reached your daily limit"}
        return {"status": "sent", "id": "re_1", "error": None}
    monkeypatch.setattr(emailer, "send", send)

    code, summary = main_at(monkeypatch, H0)
    assert code == 1 and [to for to, _ in handed] == ["p0", "p1", "p2"]
    assert summary["emails_refused"] == {"resend 429 daily_quota_exceeded": 2}
    lines = own_lines(capsys.readouterr().out)
    assert lines[-1].endswith("] exit code 1: 2 emails could not be sent (resend 429 daily_quota_exceeded: 2); the "
                              "next hours try again.")
    assert_no_subscriber_data(lines, "daily limit")

    handed.clear(); full[0] = False
    code, summary = main_at(monkeypatch, H0 + 3600)
    assert code == 0 and summary["alerts"] == []
    assert handed == [("p1", "West Dallas: orange air now (10 AM)"), ("p2", "West Dallas: orange air now (10 AM)")]
    handed.clear()
    assert main_at(monkeypatch, H0 + 2 * 3600)[0] == 0 and handed == []
    assert [(r["subscription_id"], r["status"]) for r in rows("SELECT * FROM sends ORDER BY subscription_id")] == [
        (p["id"], "sent") for p in people]


class Story:
    """TEST_ZIP hour by hour, with the NowCast and the chance given instead of read and email on for
    everyone. hour(k, ...) is one run for the hour H0 + k and gives {reader: subject} of the emails that
    went out in it, without the place."""

    def __init__(self, static, monkeypatch):
        self.z, self.monkeypatch, self.readers, self.nowcast, self.failing = (
            static["zip_index"]["zips"][TEST_ZIP], monkeypatch, {}, {}, set())
        monkeypatch.setattr(R, "reached_orange", lambda z, fc, imp, t_now: imp["sensor_first"])
        monkeypatch.setattr(emailer, "send", self.send)
        self.email_for("everyone")

    def email_for(self, who: str) -> None:
        self.monkeypatch.setenv("ALERTS_DRY_RUN", "true" if who == "nobody" else "false")
        self.monkeypatch.setenv("ALERTS_SEND_TO_SUBSCRIBERS", "true" if who == "everyone" else "false")
        self.status = {"nobody": "dry_run", "test inbox": "blocked_not_test_inbox", "everyone": "sent"}[who]

    def add(self, name: str, level: str = "sensitive") -> dict:
        self.readers[name] = subscribe(f"{name}@example.com", [{"zip": TEST_ZIP, "label": None}], level, "en")
        return self.readers[name]

    def send(self, to, subject, html, text, headers=None):
        name = to.split("@")[0]
        if name in self.failing:
            return {"status": "error", "id": None, "error": "resend 429 daily_quota_exceeded: no more today"}
        assert name not in self.out                                    # never two emails in one run
        self.out[name] = subject.removeprefix("West Dallas: ")
        return {"status": self.status, "id": "re_1", "error": None}

    def hour(self, k: int, nowcast: float, chance: float = 0.0, fail: tuple = ()) -> dict:
        self.nowcast[k], self.failing, self.out = nowcast, set(fail), {}
        state = {"fresh": [1], "sensors": [], "nowcast_max": nowcast, "nowcast_prev_max": self.nowcast.get(k - 1),
                 "prob_max": chance, "recent_max": [self.nowcast.get(k - j) for j in (3, 2, 1, 0)]}
        self.monkeypatch.setattr(R, "zip_state", lambda z, fc: state)
        self.summary = {"alerts": [], "improving": [], "sends": {}, "no_data": 0}
        t_now = H0 + k * 3600
        with dbm.connect() as db:
            db.init()
            R.handle_zip(db, TEST_ZIP, self.z, {"threshold": 0.14}, db.confirmed_subscriptions(), t_now,
                         R.iso(t_now + 3900), self.summary)
        return self.out


@pytest.fixture
def story(env, static, monkeypatch):
    return Story(static, monkeypatch)


def test_orange_air_is_news_to_who_was_only_told_of_a_chance(story):
    """The forecast's email says that the air will probably stay below orange."""
    story.add("ana")
    assert story.hour(0, 24.0, 0.25) == {"ana": "25% chance of orange air by noon"}
    assert story.hour(1, 43.0, 0.5) == {"ana": "orange air now (10 AM)"}
    assert [story.hour(k, 45.0, 0.5) for k in range(2, 7)] == [{}] * 5             # the 6-hour pause
    assert story.hour(7, 45.0, 0.5) == {"ana": "orange air now (4 PM)"}
    assert (story.hour(8, 30.0), story.hour(9, 20.0)) == ({}, {"ana": "air alert is over (6 PM)"})


def test_a_catch_up_that_says_less_than_the_alert_does_not_count_as_the_alert(story):
    story.add("ana"), story.add("ben"), story.add("cal", "everyone")
    assert story.hour(0, 60.0, fail=("ben", "cal")) == {"ana": "red air now (9 AM)"}
    story.add("late")
    # An hour of orange: whoever has heard nothing yet gets that (not cal, who chose red and up).
    assert story.hour(1, 53.2) == dict.fromkeys(("ben", "late"), "orange air now (10 AM)")
    assert story.hour(2, 60.3) == dict.fromkeys(("ben", "cal", "late"), "red air now (11 AM)")
    assert story.hour(3, 66.7) == story.hour(4, 40.0) == {}
    story.add("later")
    assert story.hour(5, 30.0, 0.2) == {"later": "20% chance of orange air by 5 PM"}
    assert story.hour(6, 60.0) == dict.fromkeys(("ana", "ben", "cal", "late", "later"), "red air now (3 PM)")


def test_a_note_that_failed_is_tried_again_for_six_hours_and_only_while_no_alert_is_open(story):
    story.add("ana"), story.add("ben")
    both = dict.fromkeys(("ana", "ben"), "red air now (9 AM)")
    assert (story.hour(0, 60.0), story.hour(1, 20.0)) == (both, {})
    assert story.hour(2, 10.0, fail=("ben",)) == {"ana": "air alert is over (11 AM)"}
    assert story.hour(2, 10.0, fail=("ben",)) == story.hour(3, 10.0, fail=("ben",)) == {}
    story.add("late")                                                   # was told of no alert: gets no note
    assert story.hour(4, 10.0) == {"ben": "air alert is over (1 PM)"}
    assert story.hour(5, 10.0) == {}
    # The next episode. Its note fails for ana until a new alert makes it untrue.
    assert set(story.hour(6, 40.0)) == {"ana", "ben", "late"}
    story.hour(7, 20.0)
    assert set(story.hour(8, 10.0, fail=("ana",))) == {"ben", "late"}
    assert story.hour(9, 36.0) == dict.fromkeys(("ana", "ben", "late"), "orange air now (6 PM)")
    story.hour(10, 20.0)
    assert set(story.hour(11, 10.0, fail=("ana",))) == {"ben", "late"}
    for k in range(12, 18):
        assert story.hour(k, 10.0, fail=("ana",)) == {} and story.summary["emails"]["error"] == 1
    assert story.hour(18, 10.0) == {} and story.summary["emails"]["error"] == 0        # 6 hours are over


def test_a_second_run_of_an_hour_sends_what_failed_and_what_is_worse(story):
    story.add("ana"), story.add("ben")
    assert story.hour(0, 24.0, 0.25, fail=("ben",)) == {"ana": "25% chance of orange air by noon"}
    assert story.hour(0, 24.0, 0.25) == {"ben": "25% chance of orange air by noon"}
    for nowcast, subject in ((40.0, "orange"), (60.0, "red"), (130.0, "purple"), (230.0, "Hazardous")):
        got = story.hour(0, nowcast, fail=("ben",))                     # a value that was missing came in
        assert set(got) == {"ana"} and subject.lower() in got["ana"].lower()
        assert set(story.hour(0, nowcast)) == {"ben"} and story.hour(0, nowcast) == {}
    assert story.hour(1, 230.0) == {}


@pytest.mark.parametrize("forced", [1, 5, 6])
def test_a_forced_test_alert_changes_nothing_for_the_subscribers(story, forced):
    """Its row has the clock hour, an hour later than the rows of the run that follows it."""
    def hour(k, *a, **kw):
        if k + 1 == forced:                                             # forced just before this run
            with dbm.connect() as db:
                assert db.insert_alert(TEST_ZIP, "test", H0 + forced * 3600, "forecast", {"forced": True})
        return set(story.hour(k, *a, **kw))
    story.add("ana")
    assert hour(0, 60.0) == {"ana"}
    story.add("late")
    assert [hour(k, nowcast) for k, nowcast in ((1, 60.0), (2, 60.0), (3, 20.0))] == [{"late"}, set(), set()]
    assert hour(4, 10.0) == {"ana", "late"}                             # the note that the alert is over
    assert hour(5, 10.0, 0.2) == set()                                  # a mere chance still waits


@pytest.mark.parametrize("before", ["nobody", "test inbox"])
def test_once_email_is_on_for_everyone_only_an_email_that_went_out_counts(story, before):
    """While it is off, a printed or held-back email counts, so the hours pass as they would with it on."""
    story.email_for(before)
    story.add("ana")
    assert (set(story.hour(0, 40.0)), story.hour(1, 41.0)) == ({"ana"}, {})
    story.email_for("everyone")
    assert (story.hour(2, 42.0), story.hour(3, 43.0)) == ({"ana": "orange air now (11 AM)"}, {})


def test_the_note_goes_to_nobody_whose_alert_was_only_printed(story):
    story.email_for("nobody")
    story.add("ana")
    assert set(story.hour(0, 40.0)) == {"ana"}
    story.email_for("everyone")
    assert (story.hour(1, 20.0), story.hour(2, 10.0), story.hour(3, 10.0)) == ({}, {}, {})


def test_who_unsubscribes_during_the_run_gets_no_email_after_it(story, monkeypatch):
    story.add("ana")
    ben = story.add("ben")

    def send(to, *a, **kw):
        with dbm.connect() as db:                                       # ben clicks Unsubscribe as ana's email goes out
            db.delete_subscription_by_token(ben["unsubscribe_token"])
        return story.send(to, *a, **kw)
    monkeypatch.setattr(emailer, "send", send)
    assert story.hour(0, 40.0) == {"ana": "orange air now (9 AM)"}
    assert len(rows("SELECT * FROM sends")) == 1

    def broken(self, sub_id):
        raise FakeFailure(LEAKY_MESSAGE)
    monkeypatch.setattr(dbm.DB, "subscription_exists", broken)          # the database does not say: it goes out
    assert story.hour(1, 60.0) == {"ana": "red air now (10 AM)"}


@pytest.mark.parametrize("seed", range(6))
def test_nobody_is_left_with_an_email_that_says_the_air_is_better_than_it_is(story, seed):
    """Random days, with emails that fail and readers who join late. While a sensor shows orange or
    worse, the last email of every reader whose email goes out this hour says that the air is at least
    that bad, and is from the last 6 hours."""
    rng = np.random.default_rng(seed)
    rank = {"chance": 0, "orange": 1, "red": 2, "purple": 3}
    last, checked, nowcast = {}, 0, 20.0                                # last: {reader: (hour, rank; None for "over")}
    for k in range(40):
        if k in (0, 5, 17):
            story.add(f"s{k}"), story.add(f"e{k}", "everyone")
        nowcast = float(np.clip(nowcast * rng.choice([0.4, 0.8, 1.0, 1.3, 1.9]), 8.0, 170.0))
        chance = float(rng.choice([0.0, 0.3]))
        fail = tuple(n for n in story.readers if rng.random() < 0.25)
        for name, subject in story.hour(k, nowcast, chance, fail).items():
            said = next((r for word, r in rank.items() if word in subject.split(" of ")[0]), None)
            if said is None:                                            # "air alert is over"
                assert "over" in subject and nowcast < 35.5 and last[name][1] is not None
            last[name] = (k, said)
        now = 3 if nowcast >= 125.5 else 2 if nowcast >= 55.5 else 1 if nowcast >= 35.5 else None
        for name in story.readers:
            if now is None or name in fail or (now == 1 and name.startswith("e")):
                continue
            hour, said = last[name]
            assert said is not None and said >= now and k - hour < 6
            checked += 1
    assert checked >= 20


def test_the_worst_air_is_handled_first(env, static, monkeypatch):
    """When the day's emails run out, it is the forecasts and the notes that wait, not a red alert."""
    states = {"1": ("orange", "forecast", 20.0), "2": None, "3": ("orange", "sensor_first", 40.0),
              "4": ("purple", "sensor_first", 130.0), "5": ("purple", "sensor_first", 300.0),
              "6": ("red", "sensor_first", 60.0), "7": "broken"}

    def zip_state(z, fc):
        if states[z] == "broken":
            raise FakeFailure(LEAKY_MESSAGE)
        return {"nowcast_max": states[z][2] if states[z] else 5.0, "key": z}
    with monkeypatch.context() as m:
        m.setattr(R, "zip_state", zip_state)
        m.setattr(R, "decide", lambda st, threshold: states[st["key"]] and dict(
            zip(("level", "kind"), states[st["key"]])))
        assert sorted(states, key=lambda z: R.urgency(z, {"threshold": 0.5})) == ["5", "4", "6", "3", "1", "2", "7"]

    # In a run: the ZIP codes of the sensor that reads red come before every other one.
    order = []
    monkeypatch.setattr(R, "handle_zip", lambda db, zip_code, *a, **kw: order.append(zip_code))
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: cf1_for(70.0) for h in hours})
    run_at(H0)
    bad = zips_using(static, target_sensor(static))
    assert set(order[:len(bad)]) == bad and len(order) == len(static["zip_index"]["zips"])
    assert order[:len(bad)] == sorted(bad)


def test_stale_sensor_means_no_data_and_no_alert(env, static):
    # Readings end 3 hours before the run's hour: every sensor is stale (more than 2 hours old).
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, 2, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    summary = run_at(H0)
    assert summary["alerts"] == []
    assert summary["no_data"] == len(static["zip_index"]["zips"])
    payload = rows("SELECT payload FROM alert_status WHERE zip = ?", (TEST_ZIP,))[0]["payload"]
    assert payload["status"] == "no_data" and payload["nowcast"] is None and payload["active_alert"] is None


def test_without_a_model_sensor_first_alerts_still_run(env, static, monkeypatch, capsys):
    monkeypatch.setattr(R, "load_model", _missing_model)
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    summary = run_at(H0)
    assert TEST_ZIP in {a["zip"] for a in summary["alerts"]}
    assert "no trained model" in capsys.readouterr().out


def _missing_model():
    raise FileNotFoundError("alerts/models/forecast_v1_meta.json")


REAL_LOAD_MODEL = R.load_model             # the env fixture puts fake_model in its place


@pytest.mark.parametrize("failure", ["booster file missing", "predict fails"])
def test_a_model_that_cannot_be_used_still_leaves_the_sensor_first_alerts(env, static, monkeypatch, capsys,
                                                                          tmp_path, failure):
    """A missing booster file raises LightGBMError, not FileNotFoundError, and a model can also fail
    when it predicts. The hour goes on without probabilities: the alerts from current readings and
    the ZIP statuses still go out, and the log names the error's type only."""
    if failure == "booster file missing":
        meta = {"model": "forecast_v1", "threshold": 0.5, "features": list(F.FEATURES)}
        (tmp_path / "forecast_v1_meta.json").write_text(json.dumps(meta))          # no forecast_v1.txt
        monkeypatch.setattr(C, "MODELS", tmp_path)
        monkeypatch.setattr(R, "load_model", REAL_LOAD_MODEL)
        error = "LightGBMError"
    else:
        class Broken(FakeBooster):
            def predict(self, X):
                raise ValueError("feature shape mismatch for someone@example.com")
        monkeypatch.setattr(R, "load_model", lambda: (fake_model()[0], Broken(), Identity()))
        error = "ValueError"
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    subscribe("sensitive.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en")

    summary = run_at(H0)

    assert {"zip": TEST_ZIP, "level": "orange", "kind": "sensor_first"} in summary["alerts"]
    assert summary["errors"] == [] and summary["emails"]["dry_run"] == 1
    assert len(rows("SELECT * FROM alert_status")) == len(static["zip_index"]["zips"])
    fc = rows("SELECT * FROM forecasts WHERE sensor_index = ?", (target_sensor(static),))
    assert fc and fc[0]["prob"] is None and fc[0]["model_version"] is None
    lines = own_lines(capsys.readouterr().out)
    assert sum(line.endswith(f"] WARNING: the model could not be used ({error}); forecast alerts are off this "
                             "hour, alerts from current readings still run") for line in lines) == 1
    assert not any("someone@example.com" in line or "shape mismatch" in line for line in lines)


@pytest.mark.parametrize("failure", ["no model files", "feature list differs", "predict fails"])
def test_a_model_that_cannot_be_used_makes_the_run_fail_after_the_hour(env, static, monkeypatch, capsys, tmp_path,
                                                                       failure):
    """The hour still runs without forecast alerts: the alerts from current readings and every ZIP
    status go out. Then the run exits with code 1, so a missing or broken model is not passed over
    hour after hour with every run marked as passed."""
    if failure == "predict fails":
        class Broken(FakeBooster):
            def predict(self, X):
                raise ValueError("feature shape mismatch")
        monkeypatch.setattr(R, "load_model", lambda: (fake_model()[0], Broken(), Identity()))
        error = "ValueError"
    else:
        if failure == "feature list differs":
            features = list(F.FEATURES)[::-1]
            assert features != list(F.FEATURES)
            meta = {"model": "forecast_v1", "threshold": 0.5, "features": features}
            (tmp_path / "forecast_v1_meta.json").write_text(json.dumps(meta))
        monkeypatch.setattr(C, "MODELS", tmp_path)                    # no model files, or a meta file only
        monkeypatch.setattr(R, "load_model", REAL_LOAD_MODEL)
        error = "RuntimeError" if failure == "feature list differs" else "FileNotFoundError"
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})

    code, summary = main_at(monkeypatch, H0)

    assert code == 1 and summary["model_error"] == error
    assert summary["errors"] == [] and summary["fetch_error"] is None and summary["no_current_data"] is False
    assert {"zip": TEST_ZIP, "level": "orange", "kind": "sensor_first"} in summary["alerts"]
    assert len(rows("SELECT * FROM alert_status")) == len(static["zip_index"]["zips"])
    assert own_lines(capsys.readouterr().out)[-1].endswith(
        f"] exit code 1: the model could not be used ({error}); forecast alerts were off this hour, and the "
        f"alerts from current readings still ran.")


def test_probabilities_and_forecast_rows_are_for_the_zip_index_sensors_only(env, static):
    """The fetch set's other sensors are read only as neighbors: their own neighbors are not all
    read, so their features would not match training, and they get no probability and no row."""
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {})
    core, fetched = set(R.core_sensors(static)), set(R.fetch_set(static))
    assert core < fetched                                              # there are neighbors only
    with dbm.connect() as db:
        db.init()
        fc = R.forecast(db, static, R.fetch_set(static), H0, weather_frames={})
    assert set(fc["prob"]) == core
    assert {r["sensor_index"] for r in rows("SELECT sensor_index FROM forecasts WHERE time_utc = ?", (H0,))} == core


# ── The PurpleAir fetch: one sensor at a time, within its time limit ─────────
def history_answer(hours: list[int], cf1: float = LOW_CF1) -> dict:
    return {"fields": ["time_stamp", "pm2.5_cf_1_a", "pm2.5_cf_1_b", "humidity"],
            "data": [[h, cf1, cf1, 50.0] for h in hours]}


def test_one_sensors_bad_answer_does_not_stop_the_fetch(env, static, monkeypatch, capsys):
    """A 200 whose body is not JSON, rows without a time stamp, or a PurpleAir error each fail
    that sensor only: the others are read and stored. Each request uses the hourly fetch's short
    retries and timeout, and nothing is cached."""
    sensors = R.fetch_set(static)[:4]
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    answers = {sensors[0]: ValueError("Expecting value: line 1 column 1 (char 0)"),
               sensors[1]: {"fields": ["pm2.5_cf_1_a"], "data": [[5.0]]},
               sensors[2]: pa.PurpleAirError("HTTP 404 NotFoundError: no such sensor"),
               sensors[3]: history_answer(hours)}
    calls = []

    def history(sid, start, end, **kw):
        calls.append(kw)
        answer = answers[sid]
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(pa, "history", history)
    with dbm.connect() as db:
        db.init()
        stats = R.fetch_new_hours(db, sensors, H0)

    assert stats == {"calls": 1, "rows": len(hours), "failed": 3, "skipped": 0, "out_of_points": False}
    assert R.fetch_problem(stats) is None                              # one sensor was read
    assert {r["sensor_index"] for r in rows("SELECT sensor_index FROM sensor_hourly")} == {sensors[3]}
    assert calls == [{"use_cache": False, "retry_delays": R.FETCH_RETRY_DELAYS, "timeout": R.FETCH_TIMEOUT_S,
                      "retry_timeouts": False}] * 4
    assert [line.split("] ", 1)[1] for line in own_lines(capsys.readouterr().out)] == [
        f"sensor {sensors[0]}: fetch failed (ValueError)", f"sensor {sensors[1]}: fetch failed (KeyError)",
        f"sensor {sensors[2]}: fetch failed (HTTP 404 NotFoundError: no such sensor)"]


def test_a_bad_answer_no_longer_stops_the_hour(env, static, monkeypatch, capsys):
    """The hour's fetch with one unreadable answer: the other sensors' readings are stored and the
    ZIP loop runs, so an orange sensor still alerts."""
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    target = target_sensor(static)
    broken = next(s for s in R.fetch_set(static) if s != target)

    def history(sid, start, end, **kw):
        if sid == broken:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return history_answer(hours, ORANGE_CF1 if sid == target else LOW_CF1)
    monkeypatch.setattr(pa, "history", history)
    summary = R.run(now=datetime.fromtimestamp(H0 + 3600 + 420, timezone.utc), weather_frames={})
    assert summary["errors"] == [] and summary["fetch_error"] is None
    assert {"zip": TEST_ZIP, "level": "orange", "kind": "sensor_first"} in summary["alerts"]
    lines = own_lines(capsys.readouterr().out)
    assert any(line.endswith(f"] sensor {broken}: fetch failed (ValueError)") for line in lines)
    assert any(line.endswith(f"] PurpleAir: {len(R.fetch_set(static)) - 1} calls, "
                             f"{(len(R.fetch_set(static)) - 1) * len(hours)} rows stored, 1 failed")
               for line in lines)


def test_an_hour_counts_as_complete_only_some_minutes_after_its_end(env, static, monkeypatch):
    """A run right on the hour stays with the hour before, which PurpleAir has for every sensor: asked too
    early for the new one, it answers with nothing and can go on doing so when the regular run asks."""
    asked = []
    monkeypatch.setattr(pa, "history", lambda sid, start, end, **kw: asked.append(end) or history_answer([], LOW_CF1))
    for seconds, hour in ((0, H0 - 3600), (15, H0 - 3600), (R.SETTLE_S - 1, H0 - 3600), (R.SETTLE_S, H0),
                          (420, H0), (3599, H0), (3600 + 15, H0)):
        asked.clear()
        summary = R.run(now=datetime.fromtimestamp(H0 + 3600 + seconds, timezone.utc), weather_frames={})
        assert summary["hour_utc"] == R.iso(hour), seconds
        assert set(asked) == {hour + 3600}, seconds            # never a request that reaches into the new hour
    from alerts import timer
    assert R.SETTLE_S < timer.MINUTE * 60                      # the regular run is never too early


def test_the_fetch_starts_no_request_after_its_time_limit(env, static, monkeypatch, capsys):
    sensors = R.fetch_set(static)[:6]
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    now = [0.0]

    def history(sid, start, end, **kw):
        now[0] += 100.0                                                # a slow PurpleAir: 100 s a request
        return history_answer(hours)
    monkeypatch.setattr(pa, "history", history)
    with dbm.connect() as db:
        db.init()
        stats = R.fetch_new_hours(db, sensors, H0, clock=lambda: now[0])

    # Requests start at 0, 100 and 200 s; at 300 s the 5-minute limit is reached.
    assert stats == {"calls": 3, "rows": 3 * len(hours), "failed": 0, "skipped": 3, "out_of_points": False}
    assert len({r["sensor_index"] for r in rows("SELECT sensor_index FROM sensor_hourly")}) == 3
    [line] = own_lines(capsys.readouterr().out)
    assert line.endswith("] PurpleAir: the fetch reached its 5-minute limit; 3 sensors were not read this hour")


def test_the_fetch_order_takes_the_sensors_in_turn_the_zip_index_sensors_first():
    """Each pair is a sensor and the first hour it is missing; `tries` gives the number of the last
    try of each sensor tried before. The ZIP index's sensors come before the ones read only as their
    neighbors; within each group the sensors never tried come first (by sensor number), then the one
    tried longest ago. How long a sensor has gone unread does not count, so one that fails every
    hour is not put first every hour."""
    t = H0
    due = [(9, t), (5, t - 3 * 3600), (1, t), (7, t - 3600), (3, t - 13 * 3600), (8, t - 13 * 3600),
           (2, t - 3600)]
    core = {1, 2, 3, 5, 7}
    assert R.fetch_order(due, core, {}) == [                           # nothing tried yet
        (1, t), (2, t - 3600), (3, t - 13 * 3600), (5, t - 3 * 3600), (7, t - 3600), (8, t - 13 * 3600), (9, t)]
    tries = {3: 40, 5: 12, 1: 41, 8: 7, 4: 2}                          # 2, 7 and 9 never tried; 4 is not due
    assert R.fetch_order(due, core, tries) == [
        (2, t - 3600), (7, t - 3600), (5, t - 3 * 3600), (3, t - 13 * 3600), (1, t), (9, t), (8, t - 13 * 3600)]
    assert R.fetch_order(due, None, tries) == [                        # no core set: every sensor counts as one
        (2, t - 3600), (7, t - 3600), (9, t), (8, t - 13 * 3600), (5, t - 3 * 3600), (3, t - 13 * 3600), (1, t)]
    assert R.fetch_order(due, None, {}) == sorted(due)


def test_while_the_fetch_keeps_being_cut_short_every_sensor_is_still_read_in_turn(env, static, monkeypatch):
    """PurpleAir answers, but slowly (100 s a request), so each hour only 3 of these 6 sensors are
    read. The ones not tried are tried first the next hour, from the first hour they are missing,
    so no sensor's latest reading is ever more than an hour old (sorted by sensor number alone, the
    same 3 would be skipped every hour and go out of date)."""
    sensors = R.fetch_set(static)[:6]
    write_hours(static, [H0 - 3600], {})                               # every sensor read up to the hour before H0
    now, asked, order = [0.0], [], []

    def history(sid, start, end, **kw):
        now[0] += 100.0
        asked.append((sid, start))
        return history_answer(list(range(start, end, 3600)))
    monkeypatch.setattr(pa, "history", history)
    for k in range(4):
        t = H0 + k * 3600
        asked.clear()
        with dbm.connect() as db:
            stats = R.fetch_new_hours(db, sensors, t, clock=lambda: now[0], core=set(sensors))
            latest = db.latest_sensor_hours()
        assert (stats["calls"], stats["skipped"]) == (3, 3)
        assert max(t - latest[s] for s in sensors) == 3600
        order.append(list(asked))
    a, b = sensors[:3], sensors[3:]
    assert order == [[(s, H0) for s in a], [(s, H0) for s in b], [(s, H0 + 3600) for s in a],
                     [(s, H0 + 2 * 3600) for s in b]]


@pytest.mark.parametrize("more_than_core", [1, -3])
def test_while_purpleair_stays_slow_the_zip_index_sensors_take_turns_first(env, static, monkeypatch, more_than_core):
    """When requests are so slow that one more sensor than the ZIP index has is read each hour: every
    ZIP index sensor every hour, and the neighbors one an hour in turn, so each is read within as many
    hours as there are neighbors. Slower still, when 3 fewer than the ZIP index's sensors are read: they
    take turns, so none is ever more than an hour behind, and the neighbors, which only feed the
    forecast, are not read (one turn over all the sensors together would leave more of the ZIP index's
    sensors without the latest hour)."""
    sensors, core = R.fetch_set(static), R.core_sensors(static)
    neighbors = sorted(set(sensors) - set(core))
    per_hour = len(core) + more_than_core                              # requests that start within the 5 minutes
    seconds = R.FETCH_BUDGET_S / (per_hour - 0.5)
    assert neighbors and per_hour == math.ceil(R.FETCH_BUDGET_S / seconds)
    write_hours(static, [H0 - 3600], {})                               # every sensor read up to the hour before H0
    now, read = [0.0], []

    def history(sid, start, end, **kw):
        now[0] += seconds
        read.append(sid)
        return history_answer(list(range(start, end, 3600)))
    monkeypatch.setattr(pa, "history", history)
    for k in range(len(neighbors)):
        t = H0 + k * 3600
        read.clear()
        with dbm.connect() as db:
            stats = R.fetch_new_hours(db, sensors, t, clock=lambda: now[0], core=set(core))
            latest = db.latest_sensor_hours()
        assert (stats["calls"], stats["skipped"]) == (per_hour, len(sensors) - per_hour)
        assert max(t - latest[s] for s in core) <= 3600
        if more_than_core > 0:
            assert sorted(read[:len(core)]) == core and read[len(core):] == [neighbors[k]]
        else:
            assert not set(read) & set(neighbors)


def test_sensors_that_fail_every_hour_take_only_their_turn(env, static, monkeypatch):
    """Four sensors whose requests fail after about 96 seconds each (a slow 503, tried three times)
    use up a whole hour's 5 minutes when they come first, as they do here in the first hour. Taking
    turns, they cannot do it again: from then on every healthy sensor is read every hour. (Ordered
    by the latest reading stored, the failing sensors, never read, would come first every hour, and
    no healthy sensor would be read again.)"""
    sensors = R.fetch_set(static)[:8]
    failing, healthy = sensors[:4], sensors[4:]
    write_hours(static, [H0 - 3600], {})                               # every sensor read up to the hour before H0
    now, asked = [0.0], []

    def history(sid, start, end, **kw):
        asked.append(sid)
        if sid in failing:
            now[0] += 96.0
            raise pa.PurpleAirError("gave up after retries (HTTP 503)")
        now[0] += 1.0
        return history_answer(list(range(start, end, 3600)))
    monkeypatch.setattr(pa, "history", history)
    for k in range(4):
        t = H0 + k * 3600
        asked.clear()
        with dbm.connect() as db:
            stats = R.fetch_new_hours(db, sensors, t, clock=lambda: now[0], core=set(sensors))
            latest = db.latest_sensor_hours()
        if k == 0:                                                     # 0, 96, 192 and 288 s: the limit
            assert asked == failing and (stats["calls"], stats["failed"], stats["skipped"]) == (0, 4, 4)
        else:
            assert asked[:4] == healthy and all(latest[s] == t for s in healthy)
            assert (stats["calls"], stats["failed"], stats["skipped"]) == (4, 4, 0)


def test_the_fetch_keeps_the_order_of_its_tries_for_the_next_hour(env, static, monkeypatch):
    """A sensor read and a sensor that failed both go to the end of the order (their tries are
    numbered on from the highest stored), and so does one that found the account out of points;
    a sensor skipped for lack of time keeps its place."""
    sensors = R.fetch_set(static)[:6]
    now, answers = [0.0], {sensors[1]: pa.PurpleAirError("HTTP 500")}

    def history(sid, start, end, **kw):
        now[0] += 100.0
        if sid in answers:
            raise answers[sid]
        return history_answer([start])
    monkeypatch.setattr(pa, "history", history)
    with dbm.connect() as db:
        db.init()
        db.record_sensor_fetch_tries([(sensors[5], 7)])                # tried in an earlier hour, as try 7
        stats = R.fetch_new_hours(db, sensors, H0, clock=lambda: now[0], core=set(sensors))
        assert (stats["calls"], stats["failed"], stats["skipped"]) == (2, 1, 3)   # at 0, 100 and 200 s
        assert db.sensor_fetch_tries() == {sensors[0]: 8, sensors[1]: 9, sensors[2]: 10, sensors[5]: 7}
        answers[sensors[4]] = pa.OutOfPoints("PurpleAir says the account is out of points (HTTP 402)")
        stats = R.fetch_new_hours(db, sensors, H0 + 3600, clock=lambda: now[0], core=set(sensors))
        assert stats["out_of_points"] and (stats["calls"], stats["failed"]) == (1, 1)
        assert db.sensor_fetch_tries() == {sensors[0]: 8, sensors[1]: 9, sensors[2]: 10, sensors[3]: 11,
                                           sensors[4]: 12, sensors[5]: 7}


def test_the_hourly_fetch_reads_the_zip_index_sensors_before_their_neighbors(env, static, monkeypatch):
    """The first hour, with no sensor tried yet: the ZIP index's sensors, then their neighbors."""
    core = R.core_sensors(static)
    neighbors = sorted(set(R.fetch_set(static)) - set(core))
    assert neighbors and R.fetch_set(static) != core + neighbors       # sensor numbers alone would mix them
    asked = []

    def history(sid, start, end, **kw):
        asked.append(sid)
        return history_answer(list(range(start, end, 3600)))
    monkeypatch.setattr(pa, "history", history)
    code, summary = main_with_fetch(monkeypatch, H0)
    assert asked == core + neighbors
    assert code == 0 and summary["fetch_error"] is None


def test_a_value_that_is_not_a_number_fails_only_its_sensor(env, static, monkeypatch, capsys):
    """Each sensor's values are read as numbers inside its own try: a value that is not a number
    fails that sensor (none of its rows is stored) and the other sensors' rows are stored. Null, NaN
    and infinity are stored as missing, and a number sent as text is read as that number."""
    sensors = R.fetch_set(static)[:4]
    fields = ["time_stamp", "pm2.5_cf_1_a", "pm2.5_cf_1_b", "humidity"]
    answers = {sensors[0]: [[H0 - 3600, 5.0, 5.0, 50.0], [H0, "n/a", 5.0, 50.0]],
               sensors[1]: [[H0 - 3600, 5.0, [5.0], 50.0], [H0, 5.0, 5.0, 50.0]],
               sensors[2]: [[H0 - 3600, None, float("nan"), float("inf")], [H0, "6.5", 6.5, 50.0]],
               sensors[3]: [[H0 - 3600, 5.0, 5.0, 50.0], [H0, 5.0, 5.0, 50.0]]}
    monkeypatch.setattr(pa, "history", lambda sid, start, end, **kw: {"fields": fields, "data": answers[sid]})
    with dbm.connect() as db:
        db.init()
        stats = R.fetch_new_hours(db, sensors, H0)

    assert stats == {"calls": 2, "rows": 4, "failed": 2, "skipped": 0, "out_of_points": False}
    stored = {(r["sensor_index"], r["time_utc"]): (r["pm25_cf_1_a"], r["pm25_cf_1_b"], r["humidity"])
              for r in rows("SELECT * FROM sensor_hourly")}
    assert stored == {(sensors[2], H0 - 3600): (None, None, None), (sensors[2], H0): (6.5, 6.5, 50.0),
                      (sensors[3], H0 - 3600): (5.0, 5.0, 50.0), (sensors[3], H0): (5.0, 5.0, 50.0)}
    assert [line.split("] ", 1)[1] for line in own_lines(capsys.readouterr().out)] == [
        f"sensor {sensors[0]}: fetch failed (ValueError)", f"sensor {sensors[1]}: fetch failed (TypeError)"]


def main_with_fetch(monkeypatch, hour_utc: int) -> tuple[int, dict | None]:
    """R.main() for the hour hour_utc with the settings check passed and the PurpleAir fetch on (the
    test replaces pa.history), but no weather download. Returns the exit code and the summary."""
    kept = {}

    def run():
        kept["summary"] = REAL_RUN(now=datetime.fromtimestamp(hour_utc + 3600 + 420, timezone.utc),
                                   weather_frames={})
        return kept["summary"]

    monkeypatch.setattr(R, "configured", lambda: [])
    monkeypatch.setattr(R, "run", run)
    return R.main([]), kept.get("summary")


def test_when_no_sensor_can_be_read_the_hour_goes_on_but_the_run_fails(env, static, monkeypatch, capsys):
    """A revoked or wrong key: PurpleAir refuses every request. The hour still runs on the readings
    already stored (an hour old here, so still fresh: the orange sensor still alerts and every ZIP
    gets its status), and main() exits with code 1, so GitHub marks the run failed instead of every
    ZIP turning "No current data" a few hours later with every run marked as passed."""
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, 0, -1)]   # up to the hour before H0
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    asked = []

    def history(sid, start, end, **kw):
        asked.append(sid)
        raise pa.PurpleAirError("HTTP 403 ApiKeyInvalidError")
    monkeypatch.setattr(pa, "history", history)

    code, summary = main_with_fetch(monkeypatch, H0)

    n = len(R.fetch_set(static))
    assert sorted(asked) == R.fetch_set(static)
    assert code == 1 and summary["errors"] == [] and summary["housekeeping_errors"] == []
    assert summary["fetch_error"] == f"no sensor could be read from PurpleAir this hour ({n} failed)"
    assert {"zip": TEST_ZIP, "level": "orange", "kind": "sensor_first"} in summary["alerts"]
    assert len(rows("SELECT * FROM alert_status")) == len(static["zip_index"]["zips"])
    lines = own_lines(capsys.readouterr().out)
    assert lines[-1].endswith(f"] exit code 1: no sensor could be read from PurpleAir this hour ({n} failed); "
                              f"this hour went on with the readings already stored.")


def test_out_of_points_fails_the_run_even_after_some_sensors_were_read(env, static, monkeypatch, capsys):
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    order = R.core_sensors(static)              # read first, before their neighbors

    def history(sid, start, end, **kw):
        if sid == order[2]:
            raise pa.OutOfPoints("PurpleAir says the account is out of points (HTTP 402)")
        return history_answer(hours)
    monkeypatch.setattr(pa, "history", history)

    code, summary = main_with_fetch(monkeypatch, H0)

    assert code == 1 and summary["errors"] == []
    assert summary["fetch_error"] == "PurpleAir says the account is out of points"
    assert len({r["sensor_index"] for r in rows("SELECT sensor_index FROM sensor_hourly")}) == 2
    lines = own_lines(capsys.readouterr().out)
    assert any(line.endswith("] PurpleAir says the account is out of points; stopping the fetch") for line in lines)
    assert lines[-1].endswith("] exit code 1: PurpleAir says the account is out of points; this hour went on "
                              "with the readings already stored.")


def test_a_fetch_failure_comes_first_in_the_exit_line(env, static, monkeypatch, capsys):
    """With a ZIP that failed too, the exit line names both, each part a sentence of its own."""
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, 0, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    monkeypatch.setattr(pa, "history", lambda sid, start, end, **kw: (_ for _ in ()).throw(
        pa.PurpleAirError("HTTP 503")))
    failing = first_affected_zip(static)
    break_zip(monkeypatch, static, "database", failing)

    code, summary = main_with_fetch(monkeypatch, H0)

    n = len(R.fetch_set(static))
    assert code == 1 and summary["errors"] == [{"zip": failing, "error": "FakeFailure"}]
    assert own_lines(capsys.readouterr().out)[-1].endswith(
        f"] exit code 1: no sensor could be read from PurpleAir this hour ({n} failed); this hour went on with "
        f"the readings already stored. These ZIP codes failed this hour: {failing} (FakeFailure). ZIP codes "
        f"not listed here were handled.")


def test_a_fetch_with_nothing_to_read_is_not_a_failure(env, static, monkeypatch, capsys):
    """Every sensor already has the hour (a second run in the same hour): no request, no failure."""
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {})
    monkeypatch.setattr(pa, "history", lambda *a, **kw: pytest.fail("no sensor is missing an hour"))
    code, summary = main_with_fetch(monkeypatch, H0)
    assert code == 0 and summary["fetch_error"] is None
    assert R.fetch_problem({"calls": 0, "rows": 0, "failed": 0, "skipped": 0, "out_of_points": False}) is None


@pytest.mark.parametrize("stats, problem", [
    ({"calls": 3, "failed": 0, "skipped": 0}, None),
    ({"calls": 3, "failed": 2, "skipped": 0}, None),                   # some sensors were read
    ({"calls": 3, "failed": 0, "skipped": 1},
     "the PurpleAir fetch reached its 5-minute limit, so 1 sensor was not read this hour"),
    ({"calls": 3, "failed": 2, "skipped": 37},
     "the PurpleAir fetch reached its 5-minute limit, so 37 sensors were not read this hour"),
    ({"calls": 0, "failed": 4, "skipped": 0}, "no sensor could be read from PurpleAir this hour (4 failed)"),
    ({"calls": 0, "failed": 9, "skipped": 31},
     "no sensor could be read from PurpleAir this hour (9 failed, 31 not tried in time)"),
    ({"calls": 3, "failed": 1, "skipped": 36, "out_of_points": True}, "PurpleAir says the account is out of points"),
])
def test_fetch_problem_names_why_the_fetch_failed(stats, problem):
    assert R.fetch_problem({"rows": 0, "out_of_points": False, **stats}) == problem


def test_a_fetch_cut_short_fails_the_run_but_the_hour_goes_on(env, static, monkeypatch, capsys):
    """PurpleAir answers, but so slowly (100 s a request) that the 5-minute limit stops the fetch
    after 3 sensors. The hour goes on with the readings already stored, so the orange sensor still
    alerts, and the run exits with code 1: otherwise ZIP codes could go dark one by one while every
    run is marked as passed."""
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, 0, -1)]   # up to the hour before H0
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    target, now = target_sensor(static), [0.0]
    real_fetch = R.fetch_new_hours
    monkeypatch.setattr(R, "fetch_new_hours", lambda db, sensors, t_now, **kw: real_fetch(
        db, sensors, t_now, clock=lambda: now[0], **kw))

    def history(sid, start, end, **kw):
        now[0] += 100.0
        return history_answer([H0], ORANGE_CF1 if sid == target else LOW_CF1)
    monkeypatch.setattr(pa, "history", history)

    code, summary = main_with_fetch(monkeypatch, H0)

    n = len(R.fetch_set(static)) - 3
    problem = f"the PurpleAir fetch reached its 5-minute limit, so {n} sensors were not read this hour"
    assert code == 1 and summary["fetch_error"] == problem
    assert summary["errors"] == [] and summary["no_current_data"] is False and summary["model_error"] is None
    assert {"zip": TEST_ZIP, "level": "orange", "kind": "sensor_first"} in summary["alerts"]
    assert len(rows("SELECT * FROM alert_status")) == len(static["zip_index"]["zips"])
    lines = own_lines(capsys.readouterr().out)
    assert any(line.endswith(f"] PurpleAir: the fetch reached its 5-minute limit; {n} sensors were not read this hour")
               for line in lines)
    assert lines[-1].endswith(f"] exit code 1: {problem}; this hour went on with the readings already stored.")


@pytest.mark.parametrize("neighbor_current", [False, True])
def test_when_no_sensor_the_zip_codes_use_is_current_the_run_fails(env, static, monkeypatch, capsys,
                                                                    neighbor_current):
    """PurpleAir keeps answering, but with no readings, so the fetch has not failed. Once every
    sensor the ZIP codes use is more than 2 hours out of date, every ZIP code shows "No current
    data" and the run exits with code 1. A current sensor read only as a neighbor does not count."""
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, 2, -1)]   # readings end 3 hours before H0
    write_hours(static, hours, {})
    if neighbor_current:
        neighbor = min(set(R.fetch_set(static)) - set(R.core_sensors(static)))
        with dbm.connect() as db:
            db.upsert_sensor_hourly([{"sensor_index": neighbor, "time_utc": H0, "pm25_cf_1_a": LOW_CF1,
                                      "pm25_cf_1_b": LOW_CF1, "humidity": 50.0}])
    monkeypatch.setattr(pa, "history", lambda sid, start, end, **kw: history_answer([]))

    code, summary = main_with_fetch(monkeypatch, H0)

    assert code == 1 and summary["no_current_data"] is True
    assert summary["fetch_error"] is None and summary["errors"] == [] and summary["model_error"] is None
    assert summary["no_data"] == len(static["zip_index"]["zips"])
    assert own_lines(capsys.readouterr().out)[-1].endswith(
        "] exit code 1: every ZIP code shows No current data: each sensor the ZIP codes use is more than 2 hours "
        "out of date.")


class _Answer:
    def __init__(self, status_code, body=None):
        self.status_code, self._body, self.text = status_code, body, "<html>maintenance</html>"

    def json(self):
        if self._body is None:
            import json as _json
            return _json.loads(self.text)                              # raises a ValueError
        return self._body


def test_purpleair_retries_are_short_for_the_hourly_fetch_and_a_body_that_is_not_json_is_an_error(monkeypatch):
    from types import SimpleNamespace
    sleeps, timeouts, answers = [], [], []
    monkeypatch.setattr(pa, "time", SimpleNamespace(sleep=sleeps.append, monotonic=lambda: 0.0))

    def get(url, params, timeout=60.0):
        timeouts.append(timeout)
        return answers.pop(0)
    monkeypatch.setattr(pa, "_get", get)

    answers[:] = [_Answer(503)] * 3
    with pytest.raises(pa.PurpleAirError, match="gave up after retries"):
        pa._retrying_get("https://purpleair.invalid", {}, delays=R.FETCH_RETRY_DELAYS, timeout=R.FETCH_TIMEOUT_S)
    assert sleeps == [2, 4] and timeouts == [30.0] * 3

    sleeps.clear(), timeouts.clear()
    answers[:] = [_Answer(503)] * 7                                    # the history download: six retries
    with pytest.raises(pa.PurpleAirError):
        pa._retrying_get("https://purpleair.invalid", {})
    assert sleeps == list(pa.RETRY_DELAYS) and timeouts == [60.0] * 7

    answers[:] = [_Answer(200)]
    with pytest.raises(pa.PurpleAirError, match="HTTP 200 with a body that is not JSON"):
        pa._retrying_get("https://purpleair.invalid", {})
    answers[:] = [_Answer(200, {"data": []})]
    assert pa._retrying_get("https://purpleair.invalid", {}) == {"data": []}


@pytest.mark.parametrize("error", ["ReadTimeout", "ConnectTimeout"])
def test_a_request_that_timed_out_is_not_tried_again_by_the_hourly_fetch(monkeypatch, error):
    """A server that did not answer within the timeout seldom answers the next try sooner, and each
    try would cost the whole timeout again: with retry_timeouts=False (the hourly fetch) the sensor
    fails at once. Other network errors are still tried again, and the history download (the
    default) still retries a timeout. The error's own message is never passed on."""
    import requests
    from types import SimpleNamespace
    sleeps, timeouts = [], []
    monkeypatch.setattr(pa, "time", SimpleNamespace(sleep=sleeps.append, monotonic=lambda: 0.0))
    raised = [getattr(requests.exceptions, error)("no answer from someone@example.com")]

    def get(url, params, timeout=60.0):
        timeouts.append(timeout)
        raise raised[0]
    monkeypatch.setattr(pa, "_get", get)
    hourly = {"delays": R.FETCH_RETRY_DELAYS, "timeout": R.FETCH_TIMEOUT_S}

    with pytest.raises(pa.PurpleAirError) as caught:
        pa._retrying_get("https://purpleair.invalid", {}, retry_timeouts=False, **hourly)
    assert str(caught.value) == f"network error: {error}, not retried"
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    assert timeouts == [30.0] and sleeps == []

    timeouts.clear()
    with pytest.raises(pa.PurpleAirError, match=rf"^gave up after retries \(network error: {error}\)$"):
        pa._retrying_get("https://purpleair.invalid", {}, **hourly)
    assert timeouts == [30.0] * 3 and sleeps == [2, 4]

    timeouts.clear(), sleeps.clear()
    raised[0] = requests.exceptions.ConnectionError("connection refused by someone@example.com")
    with pytest.raises(pa.PurpleAirError, match=r"^gave up after retries \(network error: ConnectionError\)$"):
        pa._retrying_get("https://purpleair.invalid", {}, retry_timeouts=False, **hourly)
    assert timeouts == [30.0] * 3 and sleeps == [2, 4]


def test_a_body_that_stops_arriving_is_a_timeout_too(monkeypatch):
    """When the headers came but the body stopped arriving for longer than the timeout, requests
    raises a ConnectionError holding urllib3's ReadTimeoutError, not a Timeout. The hourly fetch
    does not try that again either. A refused connection is no timeout and is still tried again,
    whether its error comes wrapped (as requests raises it) or not."""
    import requests
    import urllib3
    from types import SimpleNamespace
    sleeps, timeouts = [], []
    monkeypatch.setattr(pa, "time", SimpleNamespace(sleep=sleeps.append, monotonic=lambda: 0.0))
    raised = [requests.exceptions.ConnectionError(urllib3.exceptions.ReadTimeoutError(
        None, "https://purpleair.invalid", "Read timed out."))]

    def get(url, params, timeout=60.0):
        timeouts.append(timeout)
        raise raised[0]
    monkeypatch.setattr(pa, "_get", get)
    hourly = {"delays": R.FETCH_RETRY_DELAYS, "timeout": R.FETCH_TIMEOUT_S}

    with pytest.raises(pa.PurpleAirError, match=r"^network error: ConnectionError, not retried$"):
        pa._retrying_get("https://purpleair.invalid", {}, retry_timeouts=False, **hourly)
    assert timeouts == [30.0] and sleeps == []

    refused = urllib3.exceptions.NewConnectionError(None, "Failed to establish a new connection")
    for error in (urllib3.exceptions.MaxRetryError(None, "https://purpleair.invalid", refused), refused):
        timeouts.clear(), sleeps.clear()
        raised[0] = requests.exceptions.ConnectionError(error)
        with pytest.raises(pa.PurpleAirError, match=r"^gave up after retries \(network error: ConnectionError\)$"):
            pa._retrying_get("https://purpleair.invalid", {}, retry_timeouts=False, **hourly)
        assert timeouts == [30.0] * 3 and sleeps == [2, 4]


def test_a_real_answer_whose_body_stalls_is_tried_once_by_the_hourly_fetch(monkeypatch):
    """The same through a real socket on this machine: a server sends the headers and part of the
    body, then nothing more. The hourly fetch waits for its timeout once and does not try again;
    with timeouts retried, as the history download retries them, the request is tried again: three
    tries with the hourly fetch's two retries."""
    import socket
    import threading
    from types import SimpleNamespace
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(pa, "_key", lambda: "not-a-real-key")
    monkeypatch.setattr(pa, "time", SimpleNamespace(sleep=lambda s: None, monotonic=lambda: 0.0))
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    # accept() gives up every 0.1 s to look at `stop`: on Linux, closing the server does not wake an
    # accept() already waiting, so the thread would outlive the test
    server.settimeout(0.1)
    accepted, stop = [], threading.Event()

    def serve():
        while not stop.is_set():
            try:
                conn, _ = server.accept()
            except socket.timeout:
                continue
            except OSError:                                            # the server was closed: done
                return
            accepted.append(conn)
            conn.recv(65536)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n"
                         b'{"data": [')
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.getsockname()[1]}/v1/sensors/1/history"
    try:
        with pytest.raises(pa.PurpleAirError, match=r"^network error: ConnectionError, not retried$"):
            pa._retrying_get(url, {}, delays=R.FETCH_RETRY_DELAYS, timeout=0.5, retry_timeouts=False)
        assert len(accepted) == 1
        with pytest.raises(pa.PurpleAirError, match=r"^gave up after retries \(network error: ConnectionError\)$"):
            pa._retrying_get(url, {}, delays=R.FETCH_RETRY_DELAYS, timeout=0.5)
        assert len(accepted) == 4
    finally:
        stop.set()
        thread.join(5)
        server.close()
        for conn in accepted:
            conn.close()
    assert not thread.is_alive()                                       # the server's thread ended with the test


def test_purpleair_history_passes_its_retries_timeout_and_timeout_rule_on(monkeypatch):
    """The hourly fetch's limits reach the request itself: pa.history hands retry_delays, timeout
    and retry_timeouts to _retrying_get, and the history download keeps the long defaults."""
    import itertools
    import requests
    from types import SimpleNamespace
    sleeps, timeouts, answers = [], [], []
    ticks = itertools.count(1000.0, 10.0)                              # 10 s between calls: no spacing wait
    monkeypatch.setattr(pa, "time", SimpleNamespace(sleep=sleeps.append, monotonic=lambda: next(ticks)))
    monkeypatch.setattr(pa, "_last_call", [0.0])                       # put back afterwards, unlike a fake time

    def get(url, params, timeout=60.0):
        timeouts.append(timeout)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(pa, "_get", get)
    hourly = {"use_cache": False, "retry_delays": R.FETCH_RETRY_DELAYS, "timeout": R.FETCH_TIMEOUT_S,
              "retry_timeouts": False}

    answers[:] = [_Answer(503)] * 3
    with pytest.raises(pa.PurpleAirError, match=r"^gave up after retries \(HTTP 503\)$"):
        pa.history(123, H0, H0 + 3600, **hourly)
    assert sleeps == [2, 4] and timeouts == [30.0] * 3

    sleeps.clear(), timeouts.clear()
    answers[:] = [requests.exceptions.ReadTimeout("no answer")]
    with pytest.raises(pa.PurpleAirError, match=r"^network error: ReadTimeout, not retried$"):
        pa.history(123, H0, H0 + 3600, **hourly)
    assert sleeps == [] and timeouts == [30.0]

    answers[:] = [requests.exceptions.ReadTimeout("no answer"), _Answer(200, {"data": []})]
    assert pa.history(123, H0, H0 + 3600, use_cache=False) == {"data": []}   # the download retries a timeout
    sleeps.clear(), timeouts.clear()
    answers[:] = [_Answer(503)] * 7
    with pytest.raises(pa.PurpleAirError, match=r"^gave up after retries \(HTTP 503\)$"):
        pa.history(123, H0, H0 + 3600, use_cache=False)
    assert sleeps == list(pa.RETRY_DELAYS) and timeouts == [60.0] * 7


def test_the_hourly_weather_request_is_tried_twice_at_most(monkeypatch):
    import requests
    from types import SimpleNamespace
    sleeps, timeouts = [], []

    def get(url, params=None, headers=None, timeout=None):
        timeouts.append(timeout)
        raise requests.exceptions.ConnectTimeout("no answer")
    monkeypatch.setattr(W, "requests", SimpleNamespace(get=get, RequestException=requests.RequestException))
    monkeypatch.setattr(W, "time", SimpleNamespace(sleep=sleeps.append))
    with pytest.raises(RuntimeError, match="Open-Meteo request failed"):
        W.current_for_cells([(0, 0)], past_hours=16)
    assert timeouts == [30] * 2 and sleeps == [5]


# ── The improving note ───────────────────────────────────────────────────────
def test_the_improving_note_uses_the_episodes_highest_level_however_long_ago_it_was(env):
    """A purple alert, then orange alerts every 6 hours for 60 hours: the note is purple, so the
    "everyone" subscribers who got the purple alert also hear that the air improved. An earlier
    episode, closed by its own improving note, does not count."""
    start = H0 - 80 * 3600
    st = {"nowcast_max": 10.0, "nowcast_prev_max": 11.0}
    with dbm.connect() as db:
        db.init()
        db.insert_alert(TEST_ZIP, "red", start - 30 * 3600, "sensor_first", {})
        db.insert_alert(TEST_ZIP, "improving", start - 20 * 3600, "improving", {})
        first = db.insert_alert(TEST_ZIP, "purple", start, "sensor_first", {})
        for k in range(1, 11):
            db.insert_alert(TEST_ZIP, "orange", start + 6 * k * 3600, "sensor_first", {})
        t_now = start + 62 * 3600
        assert R.improving_due(db, TEST_ZIP, st, t_now) == {"level": "purple", "since_utc": t_now,
                                                            "first_hour_utc": start, "first_id": first,
                                                            "sensor_first": True}

        other = "75216"
        db.insert_alert(other, "red", start - 30 * 3600, "sensor_first", {})
        db.insert_alert(other, "improving", start - 20 * 3600, "improving", {})
        first = db.insert_alert(other, "orange", start, "forecast", {})
        assert R.improving_due(db, other, st, start + 2 * 3600) == {
            "level": "orange", "since_utc": start + 2 * 3600, "first_hour_utc": start, "first_id": first,
            "sensor_first": False}


def episode(nowcast_by_hour: dict[int, float], first_alert: int = H0) -> tuple[dict, dict, dict]:
    """(z, fc, imp) for reached_orange: one sensor's NowCast per hour (NaN: no reading), and a first
    alert, a forecast, at first_alert."""
    hours = sorted(nowcast_by_hour)
    fc = {"col": {7: 0}, "times": pd.to_datetime(hours, unit="s", utc=True), "fresh": np.ones((len(hours), 1), bool),
          "nowcast": np.array([[nowcast_by_hour[h]] for h in hours])}
    z = {"uses_nearest": True, "nearest": {"sensor_index": 7, "km": 3.0}, "sensors": []}
    return z, fc, {"first_hour_utc": first_alert, "sensor_first": False}


@pytest.mark.parametrize("nowcasts, reached", [
    ([30.0, 20.0, 12.0], False),                    # the hours after the alert all stayed below orange
    ([30.0, 35.5, 12.0], True),                     # orange during the 6-hour pause, with no second alert
    ([36.0, 20.0, 12.0], False),                    # the alert's own hour decided the alert: not counted again
    ([30.0, float("nan"), 12.0], None),             # an hour without a reading: it cannot be told
    ([30.0, float("nan"), 40.0], True),             # ... unless another hour was orange
])
def test_whether_the_air_really_was_orange_after_a_forecast(monkeypatch, nowcasts, reached):
    z, fc, imp = episode({H0 + k * 3600: v for k, v in enumerate(nowcasts)})
    monkeypatch.setattr(R, "zip_sensors", lambda _: [7])
    assert R.reached_orange(z, fc, imp, H0 + 2 * 3600) is reached
    assert R.reached_orange(z, fc, {**imp, "sensor_first": True}, H0 + 2 * 3600) is True


@pytest.mark.parametrize("second, current_at_first, reached", [
    ([20.0, 36.0, 12.0], True, True),               # orange at any sensor of the ZIP counts
    ([20.0, 14.0, 12.0], True, False),
    ([20.0, NAN, NAN], True, None),                 # it went silent, and it may be the one that caused the alert
    ([NAN, NAN, NAN], False, False),                # it was already silent at the alert: it says nothing either way
])
def test_a_silent_sensor_leaves_open_whether_the_air_was_orange(second, current_at_first, reached):
    fc = {"col": {7: 0, 8: 1}, "times": pd.to_datetime([H0, H0 + 3600, H0 + 7200], unit="s", utc=True),
          "nowcast": np.column_stack([[30.0, 20.0, 12.0], second]),
          "fresh": np.array([[True, current_at_first], [True, False], [True, False]])}
    z = {"uses_nearest": False, "nearest": {"sensor_index": 7, "km": 0.5}, "sensors": [7, 8]}
    assert R.reached_orange(z, fc, {"first_hour_utc": H0, "sensor_first": False}, H0 + 7200) is reached


def test_an_episode_older_than_the_readings_cannot_be_told(monkeypatch):
    z, fc, imp = episode({H0 + k * 3600: 12.0 for k in range(R.FETCH_HOURS)}, first_alert=H0 - 3 * 3600)
    monkeypatch.setattr(R, "zip_sensors", lambda _: [7])
    assert R.reached_orange(z, fc, imp, H0 + (R.FETCH_HOURS - 1) * 3600) is None


def test_an_alert_that_did_not_come_true_does_not_say_the_air_went_back_below_orange(env, static, monkeypatch, capsys):
    """A forecast alert, then clean air: the note says that the air did not reach orange. The model is
    not asked, because the only thing it knows to say is that the air has gone back below orange."""
    from alerts import messages as M
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)] + [H0 + 3600, H0 + 2 * 3600]
    write_hours(static, hours, {h: NEAR_CF1 for h in hours if h <= H0})
    subscribe("only.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "both")
    assert {"zip": TEST_ZIP, "level": "orange", "kind": "forecast"} in run_at(H0)["alerts"]
    assert run_at(H0 + 3600)["improving"] == []
    capsys.readouterr()
    monkeypatch.setattr(M, "generate", lambda *a, **kw: pytest.fail("the model was asked"))
    assert TEST_ZIP in run_at(H0 + 2 * 3600)["improving"]
    out = capsys.readouterr().out
    assert "    The air alert is over\n" in out and "    La alerta del aire terminó\n" in out
    assert "    The air in West Dallas did not reach orange.\n" in out
    assert "    El aire en West Dallas no llegó al nivel naranja.\n" in out
    # The note has the time of its own reading: this hour is the one from 10 to 11 AM in Dallas.
    assert "  subject: West Dallas: air alert is over (11 AM)\n" in out and "    Air at 11 AM: " in out
    assert "Written with AI" not in out and "Escrito con IA" not in out
    [note] = rows("SELECT * FROM alerts WHERE level = 'improving' AND zip = ?", (TEST_ZIP,))
    assert note["trigger"]["reached_orange"] is False
    # The admin page's message log has the fixed sentence too.
    [logged] = rows("SELECT * FROM alert_messages WHERE kind = 'improving' AND zip = ?", (TEST_ZIP,))
    assert logged["used"] == "fixed" and logged["reasons"] == ["not_reached"] and logged["alert_id"] == note["id"]
    assert logged["en"] == "The air in West Dallas did not reach orange."


# ── What the emails say ──────────────────────────────────────────────────────
def test_the_forecast_email_gives_the_end_of_its_window_as_a_clock_time(env, static, capsys):
    """H0 is the hour from 8 to 9 AM in Dallas: its readings are from 9 AM, and the forecast is for the
    three hours after it."""
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: NEAR_CF1 for h in hours})
    subscribe("only.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en")
    run_at(H0)
    out = capsys.readouterr().out
    assert "  subject: West Dallas: 90% chance of orange air by noon\n" in out
    assert "    90% chance the air becomes unhealthy for sensitive groups by noon\n" in out
    assert "/api/alerts/unsubscribe/one-click?token=***" in out         # the page whose button unsubscribes
    assert "there is a 90% chance" in out and "Written with AI" not in out   # there is no key: the template wrote it


def test_the_clock_in_dallas_in_winter_and_in_summer():
    assert R._local_time(int(datetime(2026, 12, 21, 15, tzinfo=timezone.utc).timestamp())) == datetime(2026, 12, 21, 9)
    assert R._local_time(int(datetime(2026, 7, 1, 15, tzinfo=timezone.utc).timestamp())) == datetime(2026, 7, 1, 10)


def test_hazardous_air_has_fixed_words_and_the_model_is_not_asked(env, static, monkeypatch, capsys):
    from alerts import messages as M
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: cf1_for(240.0) for h in hours})
    subscribe("only.person@example.com", [{"zip": TEST_ZIP, "label": None}], "everyone", "en")
    monkeypatch.setattr(M, "generate", lambda *a, **kw: pytest.fail("the model was asked"))
    assert {"zip": TEST_ZIP, "level": "purple", "kind": "sensor_first"} in run_at(H0)["alerts"]
    out = capsys.readouterr().out
    assert "  subject: West Dallas: hazardous air now (9 AM)\n" in out
    # West Dallas has no sensor of its own, so the text says "the closest sensor", not "a nearby sensor".
    assert "    The closest sensor shows the air in West Dallas is now maroon, Hazardous, the highest level.\n" in out
    assert "    - Everyone: avoid all physical activity outside.\n" in out and "Written with AI" not in out
    assert [r["reasons"] for r in rows("SELECT * FROM alert_messages")] == [["hazardous"]]


# ── The saved model files ────────────────────────────────────────────────────
def test_load_model_reads_saved_files_and_checks_features(tmp_path, monkeypatch):
    import joblib
    import lightgbm as lgb
    from sklearn.isotonic import IsotonicRegression

    rng = np.random.default_rng(0)
    X = pd.DataFrame(rng.normal(size=(400, len(F.FEATURES))), columns=list(F.FEATURES))
    X["nowcast"] = rng.uniform(0, 80, 400)
    y = (X["nowcast"] > 25).astype(int)
    booster = lgb.train({"objective": "binary", "num_leaves": 4, "min_data_in_leaf": 5, "verbose": -1,
                         "num_threads": 1, "deterministic": True}, lgb.Dataset(X, y), num_boost_round=20)
    raw = booster.predict(X)
    cal = IsotonicRegression(out_of_bounds="clip").fit(raw, y)
    booster.save_model(str(tmp_path / "forecast_v1.txt"))
    joblib.dump(cal, tmp_path / "forecast_v1_calibrator.joblib")
    meta = {"model": "forecast_v1", "threshold": 0.4, "features": list(F.FEATURES)}
    (tmp_path / "forecast_v1_meta.json").write_text(json.dumps(meta))
    monkeypatch.setattr(C, "MODELS", tmp_path)

    m, b, c = R.load_model()
    assert m["threshold"] == 0.4
    p = c.predict(b.predict(X.iloc[:5][list(F.FEATURES)]))
    assert np.all((p >= 0) & (p <= 1))

    (tmp_path / "forecast_v1_meta.json").write_text(json.dumps({**meta, "features": list(F.FEATURES)[::-1]}))
    with pytest.raises(RuntimeError, match="feature list"):
        R.load_model()


# ── The demo flag ────────────────────────────────────────────────────────────
def test_force_test_alert_goes_to_the_test_inbox_only(env, static, monkeypatch, capsys):
    monkeypatch.setenv("ALERTS_TEST_INBOX", "tester@example.com")
    sub = subscribe("tester@example.com", [{"zip": TEST_ZIP, "label": "Home"}], "sensitive", "es")
    other = subscribe("someone.else@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en")

    r = R.force_test_alert(TEST_ZIP)
    assert r["dry_run"] == 1 and r["message_used"] == "template"
    out = capsys.readouterr().out
    assert "[Prueba]" in out and "(Casa)" in out and "t***@e***.com" in out
    assert "60%" in out                                                # the fixed sample chance
    assert sub["unsubscribe_token"] not in out and other["unsubscribe_token"] not in out
    test_rows = rows("SELECT * FROM alerts WHERE level = 'test'")
    assert len(test_rows) == 1 and test_rows[0]["hour_utc"] % 3600 == 0
    assert rows("SELECT * FROM sends") == []                           # demo sends are not recorded

    # Again in the same hour: the alert row exists already, the sample is still sent.
    assert R.force_test_alert(TEST_ZIP)["dry_run"] == 1
    assert len(rows("SELECT * FROM alerts WHERE level = 'test'")) == 1


def test_a_test_alert_that_could_not_be_sent_fails_the_run_and_says_why(env, static, monkeypatch, capsys):
    monkeypatch.setenv("ALERTS_TEST_INBOX", "tester@example.com")
    answer = {"status": "error", "id": None, "error": "resend 403 validation_error: verify a domain, t***@e***.com"}
    monkeypatch.setattr(emailer, "send", lambda *a, **kw: answer)
    assert R.main(["--force-test-alert", TEST_ZIP]) == 1
    assert own_lines(capsys.readouterr().out)[-1].endswith("error 1 (resend 403 validation_error: 1)")
    monkeypatch.setattr(emailer, "send", lambda *a, **kw: {"status": "sent", "id": "re_1", "error": None})
    assert R.main(["--force-test-alert", TEST_ZIP]) == 0
    assert own_lines(capsys.readouterr().out)[-1].endswith("sent 1")


def test_force_test_alert_needs_inbox_and_known_zip(env):
    with pytest.raises(SystemExit, match="ALERTS_TEST_INBOX"):
        R.force_test_alert(TEST_ZIP)
    with pytest.raises(SystemExit, match="five-digit"):
        R.force_test_alert("7521")
    with pytest.raises(SystemExit, match="not a Dallas County ZIP"):
        R.force_test_alert("10001")


def test_without_a_purpleair_key_main_still_does_the_housekeeping(env, monkeypatch, capsys):
    """Nothing to read or forecast without PURPLEAIR_API_KEY, but with DATABASE_URL set the database
    still gets its housekeeping, so IP hashes are blanked on time and expired sign-ups deleted."""
    old_rows()
    real = R.housekeeping_only
    monkeypatch.setattr(R, "housekeeping_only", lambda: real(now=datetime.fromtimestamp(CLOCK, timezone.utc)))
    assert R.main([]) == 0
    assert old_rows_left() == set()
    lines = own_lines(capsys.readouterr().out)
    assert lines[0].endswith("] not configured (PURPLEAIR_API_KEY unset); housekeeping only")
    assert lines[1].endswith("] housekeeping only, old rows: 1 readings deleted, 1 forecasts deleted, 1 sign-up "
                             "records (IP hash blanked or record deleted), 1 unconfirmed sign-ups deleted")
    assert len(lines) == 2


def test_without_a_purpleair_key_a_failed_housekeeping_step_still_means_exit_code_1(env, monkeypatch, capsys):
    old_rows()

    def broken(self, *args, **kwargs):
        raise FakeFailure(LEAKY_MESSAGE)
    monkeypatch.setattr(dbm.DB, "prune_signup_attempts", broken)
    real = R.housekeeping_only
    monkeypatch.setattr(R, "housekeeping_only", lambda: real(now=datetime.fromtimestamp(CLOCK, timezone.utc)))
    assert R.main([]) == 1
    assert old_rows_left() == {"signup_attempts"}
    out = capsys.readouterr().out
    assert own_lines(out)[-1].endswith("] exit code 1: these housekeeping steps failed: signup_attempts "
                                       "(FakeFailure). Housekeeping steps not listed here ran.")
    assert "hunter2" not in out


def test_without_a_database_url_main_does_nothing(env, monkeypatch, capsys):
    monkeypatch.delenv("DATABASE_URL")
    monkeypatch.setattr(R, "housekeeping_only", lambda: pytest.fail("no database: nothing to clean"))
    monkeypatch.setattr(R, "run", lambda: pytest.fail("not configured: no run"))
    assert R.main([]) == 0
    [line] = own_lines(capsys.readouterr().out)
    assert line.endswith("] not configured (PURPLEAIR_API_KEY, DATABASE_URL unset); nothing to do")


# ── One ZIP's failure, the exit code and the cleanup ─────────────────────────
class FakeFailure(RuntimeError):
    """Raised by the broken stand-ins below."""


LEAKY_MESSAGE = "password=hunter2 for someone@example.com token=Zz9Zz9Zz9"     # must never reach the log
# Like the message of a database connection error, which names the host and the database user.
SECRET_MESSAGE = "host=db.example.invalid user=postgres.abcdef"
REAL_RUN = R.run                      # main_at's stand-in calls this one, so a test can call main_at twice


def assert_no_secret(*outputs: str) -> None:
    """No SECRET_MESSAGE, no part of it and no Python traceback in these outputs."""
    for text in outputs:
        for piece in (SECRET_MESSAGE, "db.example.invalid", "postgres.abcdef"):
            assert piece not in text
        assert "Traceback" not in text


def line_of(func, text: str) -> int:
    """The line number, in func's file, of the first line of func's source that holds `text`."""
    lines, start = inspect.getsourcelines(func)
    return start + next(i for i, line in enumerate(lines) if text in line)


def failure_line(out: str) -> str:
    """The one log line that names FakeFailure, without its time. It must be the last line."""
    lines = own_lines(out)
    named = [line for line in lines if "FakeFailure" in line]
    assert len(named) == 1 and named[0] == lines[-1], named
    return named[0].split("] ", 1)[1]


def first_affected_zip(static) -> str:
    """The first ZIP, in the run's order, that uses the target sensor. TEST_ZIP uses it too and
    comes later, so TEST_ZIP is handled after the failure."""
    order = list(static["zip_index"]["zips"])
    affected = zips_using(static, target_sensor(static))
    first = next(zc for zc in order if zc in affected)
    assert first != TEST_ZIP and order.index(first) < order.index(TEST_ZIP)
    return first


def main_at(monkeypatch, hour_utc: int) -> tuple[int, dict | None]:
    """R.main() for the hour hour_utc, with the settings check passed, no PurpleAir fetch and no
    weather download. Returns the exit code and the run's summary (None if the run raised)."""
    kept = {}

    def run():
        kept["summary"] = REAL_RUN(now=datetime.fromtimestamp(hour_utc + 3600 + 420, timezone.utc),
                                   skip_fetch=True, weather_frames={})
        return kept["summary"]

    monkeypatch.setattr(R, "configured", lambda: [])
    monkeypatch.setattr(R, "run", run)
    return R.main([]), kept.get("summary")


def break_zip(monkeypatch, static, where: str, failing: str) -> None:
    """Make the handling of the failing ZIP raise at one point; every other ZIP works as usual."""
    def fail_for(owner, name, is_failing):
        real = getattr(owner, name)

        def broken(*args, **kwargs):
            if is_failing(*args, **kwargs):
                raise FakeFailure(LEAKY_MESSAGE)
            return real(*args, **kwargs)
        monkeypatch.setattr(owner, name, broken)

    if where == "message":            # writing the message, after the alert row is stored
        from alerts import messages as M
        fail_for(M, "generate", lambda *a, zip_code=None, **kw: zip_code == failing)
    elif where == "database":         # storing the alert row
        fail_for(dbm.DB, "insert_alert", lambda self, zip, *a, **kw: zip == failing)
    elif where in ("sql", "sql_plain"):
        # A real database error: inside a transaction that is rolled back ("sql"), or in a plain
        # autocommit statement ("sql_plain"). Either way the connection must still work afterwards.
        real_insert = dbm.DB.insert_alert

        def insert_alert(self, zip, *args, **kwargs):
            if zip == failing and where == "sql":
                with self._transaction():
                    self._execute("SELECT * FROM no_such_table")
            elif zip == failing:
                self._execute("SELECT * FROM no_such_table")
            return real_insert(self, zip, *args, **kwargs)
        monkeypatch.setattr(dbm.DB, "insert_alert", insert_alert)
    elif where == "status":           # every write of its status
        fail_for(dbm.DB, "upsert_alert_status", lambda self, zip, *a, **kw: zip == failing)
    elif where == "sensors":          # reading its sensors
        bad = static["zip_index"]["zips"][failing]
        fail_for(R, "zip_state", lambda z, fc: z == bad)
    else:
        raise AssertionError(where)


@pytest.mark.parametrize("where", ["message", "database", "sql", "sql_plain", "status", "sensors"])
def test_one_failing_zip_does_not_stop_the_others(env, static, monkeypatch, capsys, where):
    failing = first_affected_zip(static)
    affected = zips_using(static, target_sensor(static))
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    subscribe("two.zips@example.com", [{"zip": failing, "label": "Work"}, {"zip": TEST_ZIP, "label": "Home"}],
              "sensitive", "en")
    break_zip(monkeypatch, static, where, failing)

    code, summary = main_at(monkeypatch, H0)

    # The run is marked failed and names the ZIP and the exception, never its message.
    error = "FakeFailure"
    if where in ("sql", "sql_plain"):
        error = "UndefinedTable" if env.startswith("postgres") else "OperationalError"
    assert code == 1
    assert summary["errors"] == [{"zip": failing, "error": error}]
    out = capsys.readouterr().out
    assert f"{failing}: failed ({error}) at run_hourly.py:" in out
    assert f"these ZIP codes failed this hour: {failing} ({error})" in out
    for leak in ("hunter2", "someone@example.com", "Zz9Zz9Zz9", "two.zips", "no_such_table"):
        assert leak not in out

    # Every other ZIP was handled in full: its alert, its email and its status.
    alerts = {a["zip"]: a for a in rows("SELECT * FROM alerts")}
    assert affected - {failing} <= set(alerts)
    assert affected - {failing} <= {a["zip"] for a in summary["alerts"]}
    sent = {s["alert_id"]: s["status"] for s in rows("SELECT * FROM sends")}
    assert sent[alerts[TEST_ZIP]["id"]] == "dry_run"
    status = {r["zip"]: r["payload"] for r in rows("SELECT * FROM alert_status")}
    assert set(static["zip_index"]["zips"]) - {failing} <= set(status)
    assert status[TEST_ZIP]["status"] == "ok" and status[TEST_ZIP]["active_alert"]["level"] == "orange"
    assert summary["pruned"] == {"sensor_hourly": 0, "forecasts": 0, "signup_attempts": 0,
                                 "unconfirmed_subscriptions": 0}
    assert summary["housekeeping_errors"] == []

    # The failing ZIP itself, as far as it got, and the status written for it afterwards.
    if where == "message":            # the alert is stored, its email never went out
        assert failing in alerts and alerts[failing]["id"] not in sent
        assert status[failing]["status"] == "ok" and status[failing]["active_alert"]["level"] == "orange"
    elif where in ("database", "sql", "sql_plain"):  # no alert; the status still shows the readings
        assert failing not in alerts
        assert status[failing]["status"] == "ok" and status[failing]["active_alert"] is None
        assert status[failing]["category"] == "usg"
    elif where == "status":           # alert and email done; no status could be written
        assert sent[alerts[failing]["id"]] == "dry_run"
        assert failing not in status and f"{failing}: its status could not be written either" in out
    else:                             # its readings cannot be read: "No current data"
        assert failing not in alerts
        assert status[failing]["status"] == "no_data" and status[failing]["active_alert"] is None


def test_a_failed_no_data_status_is_an_error_not_a_no_data_zip(env, static, monkeypatch, capsys):
    # Every sensor is stale, and the first ZIP's "No current data" status cannot be written.
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, 2, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    zips = list(static["zip_index"]["zips"])
    failing = zips[0]
    break_zip(monkeypatch, static, "status", failing)

    code, summary = main_at(monkeypatch, H0)

    assert code == 1 and summary["errors"] == [{"zip": failing, "error": "FakeFailure"}]
    assert summary["no_data"] == len(zips) - 1                        # the failed ZIP counts as an error only
    status = {r["zip"]: r["payload"] for r in rows("SELECT * FROM alert_status")}
    assert set(status) == set(zips) - {failing}
    assert {p["status"] for p in status.values()} == {"no_data"}
    out = capsys.readouterr().out
    assert f"{failing}: its status could not be written either" in out
    assert f"{len(zips) - 1} ZIPs without current data, 1 ZIPs with errors" in out


def test_an_unrecorded_send_does_not_stop_the_zips_other_emails(env, static, monkeypatch, capsys):
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    first = subscribe("first.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en")
    second = subscribe("second.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en")
    real_record = dbm.DB.record_send

    def record_send(self, alert_id, subscription_id, *args, **kwargs):
        if subscription_id == first["id"]:                             # the first of the two is emailed first
            raise FakeFailure(LEAKY_MESSAGE)
        return real_record(self, alert_id, subscription_id, *args, **kwargs)
    monkeypatch.setattr(dbm.DB, "record_send", record_send)

    code, summary = main_at(monkeypatch, H0)

    # The second person still got the email and it was recorded; the ZIP is reported as failed. The
    # hour's totals count both emails, the unrecorded one too.
    assert code == 1 and summary["errors"] == [{"zip": TEST_ZIP, "error": "FakeFailure"}]
    assert [(s["subscription_id"], s["status"]) for s in rows("SELECT * FROM sends")] == [(second["id"], "dry_run")]
    assert summary["emails"] == {"dry_run": 2, "sent": 0, "blocked_not_test_inbox": 0, "error": 0}
    out = capsys.readouterr().out
    assert "f***@e***.com" in out and "s***@e***.com" in out           # both emails went out (dry run)
    assert f"{TEST_ZIP}: failed (FakeFailure) at run_hourly.py:" in out and " in send_alert" in out
    for leak in ("hunter2", "someone@example.com", "Zz9Zz9Zz9", "first.person", "second.person"):
        assert leak not in out
    # Its status still shows the readings and the alert, and the other ZIPs were handled.
    payload = rows("SELECT payload FROM alert_status WHERE zip = ?", (TEST_ZIP,))[0]["payload"]
    assert payload["status"] == "ok" and payload["active_alert"]["level"] == "orange"
    assert zips_using(static, target_sensor(static)) <= {a["zip"] for a in summary["alerts"]}
    assert len(rows("SELECT * FROM alert_status")) == len(static["zip_index"]["zips"])


def test_main_returns_0_after_a_clean_run(env, static, monkeypatch, capsys):
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    code, summary = main_at(monkeypatch, H0)
    assert code == 0
    assert summary["errors"] == [] and TEST_ZIP in {a["zip"] for a in summary["alerts"]}
    assert summary["housekeeping_errors"] == []
    assert len(rows("SELECT * FROM alert_status")) == len(static["zip_index"]["zips"])
    out = capsys.readouterr().out
    assert "0 ZIPs with errors; emails: 0 dry run, 0 sent, 0 blocked (not the test inbox), 0 failed; " in out
    assert ": failed (" not in out and "exit code 1" not in out and "housekeeping:" not in out
    assert "] emails: " not in out and summary["fetch_error"] is None
    assert summary["model_error"] is None and summary["no_current_data"] is False


EVERY_FAILURE = {"fetch_error": "PurpleAir says the account is out of points", "no_current_data": True,
                 "model_error": "LightGBMError", "errors": [{"zip": TEST_ZIP, "error": "FakeFailure"}],
                 "emails": {"dry_run": 0, "sent": 100, "blocked_not_test_inbox": 0, "error": 21},
                 "housekeeping_errors": [{"table": "forecasts", "error": "OperationalError"}]}


@pytest.mark.parametrize("failure", list(EVERY_FAILURE))
def test_each_failure_alone_means_exit_code_1(monkeypatch, capsys, failure):
    clean = {"fetch_error": None, "no_current_data": False, "model_error": None, "errors": [],
             "emails": dict.fromkeys(R.EMAIL_STATUSES, 0), "housekeeping_errors": []}
    monkeypatch.setattr(R, "configured", lambda: [])
    monkeypatch.setattr(R, "run", lambda: clean)
    assert R.main([]) == 0 and own_lines(capsys.readouterr().out) == []
    monkeypatch.setattr(R, "run", lambda: {**clean, failure: EVERY_FAILURE[failure]})
    assert R.main([]) == 1
    [line] = own_lines(capsys.readouterr().out)
    assert "] exit code 1: " in line


def test_the_exit_line_names_every_failure_in_order(monkeypatch, capsys):
    """The fetch, the ZIP codes' data, the model, the ZIP codes that failed, the emails, then the
    housekeeping: one sentence or two each, every one starting with a capital letter after the first."""
    monkeypatch.setattr(R, "configured", lambda: [])
    monkeypatch.setattr(R, "run", lambda: {**EVERY_FAILURE, "emails_refused": {
        "resend 429 daily_quota_exceeded": 20, "network error ReadTimeout": 1}})
    assert R.main([]) == 1
    assert own_lines(capsys.readouterr().out)[-1].endswith(
        f"] exit code 1: PurpleAir says the account is out of points; this hour went on with the readings "
        f"already stored. Every ZIP code shows No current data: each sensor the ZIP codes use is more than 2 "
        f"hours out of date. The model could not be used (LightGBMError); forecast alerts were off this hour, "
        f"and the alerts from current readings still ran. These ZIP codes failed this hour: {TEST_ZIP} "
        f"(FakeFailure). ZIP codes not listed here were handled. 21 emails could not be sent (network error "
        f"ReadTimeout: 1, resend 429 daily_quota_exceeded: 20); the next hours try again. These housekeeping steps "
        f"failed: forecasts (OperationalError). Housekeeping steps not listed here ran.")


def test_old_forecasts_readings_and_signup_records_are_deleted(env, static, capsys):
    assert R.FORECAST_KEEP_DAYS == 90 and C.SENSOR_HOURLY_KEEP_DAYS == 7 and C.UNCONFIRMED_KEEP_DAYS == 7
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {})
    # Hours just past and just inside the limits, timed from the run's clock (CLOCK = H0 + 1h 7m):
    # 7 minutes past 90 days (deleted) and 53 minutes short of it (kept); the same for 7 days.
    old_fc, kept_fc = H0 - 90 * DAY + 3600, H0 - 90 * DAY + 7200
    old_reading, kept_reading = H0 - 7 * DAY + 3600, H0 - 7 * DAY + 7200
    with dbm.connect() as db:
        db.init()
        db.upsert_forecasts([{"time_utc": t, "sensor_index": 1, "nowcast": 5.0, "pm25": 4.0, "prob": 0.01,
                              "model_version": "forecast_v1"} for t in (old_fc, kept_fc)])
        db.upsert_sensor_hourly([{"sensor_index": 1, "time_utc": t, "pm25_cf_1_a": LOW_CF1, "pm25_cf_1_b": LOW_CF1,
                                  "humidity": 50.0} for t in (old_reading, kept_reading)])
        for ip_hash, at in (("ten-minutes-old", CLOCK - 600), ("two-hours-old", CLOCK - 2 * 3600),
                            ("25-hours-old", CLOCK - 25 * 3600)):
            db._execute("INSERT INTO signup_attempts (ip_hash, at) VALUES (?, ?)", (ip_hash, at))
    # Sign-ups, timed from the run's clock (not the computer's): unconfirmed a minute past 7 days after
    # the last confirmation email (deleted) and a minute short of it (kept); first made 30 days ago but
    # sent a new confirmation email a day ago (kept); confirmed 30 days ago (kept).
    zips = [{"zip": TEST_ZIP, "label": None}]
    stale = subscribe("stale.person@example.com", zips, "sensitive", "en", confirmed=False)
    recent = subscribe("recent.person@example.com", zips, "sensitive", "en", confirmed=False)
    resent = subscribe("resent.person@example.com", zips, "sensitive", "en", confirmed=False)
    member = subscribe("member.person@example.com", zips, "sensitive", "en")
    set_times(stale["id"], updated_at=CLOCK - 7 * DAY - 60)
    set_times(recent["id"], updated_at=CLOCK - 7 * DAY + 60)
    set_times(resent["id"], updated_at=CLOCK - DAY, created_at=CLOCK - 30 * DAY)
    set_times(member["id"], updated_at=CLOCK - 30 * DAY, created_at=CLOCK - 30 * DAY)

    summary = run_at(H0)

    assert summary["errors"] == [] and summary["housekeeping_errors"] == []
    # signup_attempts counts the record deleted plus the one whose IP hash was blanked.
    assert summary["pruned"] == {"sensor_hourly": 1, "forecasts": 1, "signup_attempts": 2,
                                 "unconfirmed_subscriptions": 1}
    assert [r["time_utc"] for r in rows("SELECT time_utc FROM forecasts WHERE sensor_index = 1")] == [kept_fc]
    assert rows("SELECT * FROM forecasts WHERE time_utc = ?", (H0,))     # this hour's forecasts are kept
    # 10 minutes old: kept with its hash; 2 hours old: kept, hash blanked; 25 hours old: deleted.
    assert [(r["ip_hash"], r["at"]) for r in rows("SELECT ip_hash, at FROM signup_attempts ORDER BY at")] == [
        (None, CLOCK - 2 * 3600), ("ten-minutes-old", CLOCK - 600)]
    assert [r["time_utc"] for r in rows("SELECT time_utc FROM sensor_hourly WHERE sensor_index = 1")] == [
        kept_reading]
    assert len(rows("SELECT * FROM sensor_hourly")) == len(R.fetch_set(static)) * len(hours) + 1
    assert sorted(r["id"] for r in rows("SELECT id FROM subscriptions")) == sorted(
        [recent["id"], resent["id"], member["id"]])
    out = capsys.readouterr().out
    assert ("old rows: 1 readings deleted, 1 forecasts deleted, 2 sign-up records (IP hash blanked or record "
            "deleted), 1 unconfirmed sign-ups deleted") in out
    assert_no_subscriber_data(own_lines(out), *(s[k] for s in (stale, recent, resent, member)
                                                for k in ("unsubscribe_token", "confirm_token")))


# ── Housekeeping, each step on its own ───────────────────────────────────────
PRUNE_METHODS = {"sensor_hourly": "prune_sensor_hourly", "forecasts": "prune_forecasts",
                 "signup_attempts": "prune_signup_attempts", "unconfirmed_subscriptions": "prune_unconfirmed"}


def old_rows() -> None:
    """One row for each housekeeping step to delete or change at run_at(H0)'s clock: a reading 8 days
    old, a forecast 91 days old, a sign-up record 2 hours old (its IP hash goes) and a sign-up still
    unconfirmed 8 days after its confirmation email."""
    with dbm.connect() as db:
        db.init()
        db.upsert_sensor_hourly([{"sensor_index": 1, "time_utc": H0 - 8 * DAY, "pm25_cf_1_a": LOW_CF1,
                                  "pm25_cf_1_b": LOW_CF1, "humidity": 50.0}])
        db.upsert_forecasts([{"time_utc": H0 - 91 * DAY, "sensor_index": 1, "nowcast": 5.0, "pm25": 4.0,
                              "prob": 0.01, "model_version": "forecast_v1"}])
        db._execute("INSERT INTO signup_attempts (ip_hash, at) VALUES (?, ?)", ("two-hours-old", CLOCK - 7200))
    sub = subscribe("never.confirmed@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en",
                    confirmed=False)
    set_times(sub["id"], updated_at=CLOCK - 8 * DAY)


def old_rows_left() -> set[str]:
    """The housekeeping steps whose row from old_rows() is still there as it was."""
    left = set()
    if rows("SELECT * FROM sensor_hourly WHERE sensor_index = 1"):
        left.add("sensor_hourly")
    if rows("SELECT * FROM forecasts WHERE sensor_index = 1"):
        left.add("forecasts")
    if rows("SELECT * FROM signup_attempts WHERE ip_hash IS NOT NULL"):
        left.add("signup_attempts")
    if rows("SELECT * FROM subscriptions WHERE confirmed = ?", (False,)):
        left.add("unconfirmed_subscriptions")
    return left


@pytest.mark.parametrize("step", list(PRUNE_METHODS))
def test_one_failing_housekeeping_step_does_not_stop_the_others(env, static, monkeypatch, capsys, step):
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {})
    old_rows()

    def broken(self, *args, **kwargs):
        raise FakeFailure(LEAKY_MESSAGE)
    monkeypatch.setattr(dbm.DB, PRUNE_METHODS[step], broken)

    code, summary = main_at(monkeypatch, H0)

    # Every other step ran; the run is marked failed and names the step and the exception only.
    assert old_rows_left() == {step}
    assert summary["pruned"] == {k: None if k == step else 1 for k in PRUNE_METHODS}
    assert summary["housekeeping_errors"] == [{"table": step, "error": "FakeFailure"}]
    assert code == 1 and summary["errors"] == []
    out = capsys.readouterr().out
    lines = own_lines(out)
    assert sum(line.endswith(f"] housekeeping: {step} failed (FakeFailure)") for line in lines) == 1
    done = [line for line in lines if "] done: " in line]
    assert len(done) == 1 and f"{step} failed" in done[0]
    assert lines[-1].endswith(f"] exit code 1: these housekeeping steps failed: {step} (FakeFailure). "
                              "Housekeeping steps not listed here ran.")
    for leak in ("hunter2", "someone@example.com", "Zz9Zz9Zz9", "never.confirmed"):
        assert leak not in out


def test_database_errors_in_housekeeping_and_a_zip_are_all_reported(env, static, monkeypatch, capsys):
    # Real database errors, one inside a transaction that is rolled back and one in a plain statement:
    # the connection must still work for the steps after them, on both engines.
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    old_rows()
    failing = first_affected_zip(static)
    break_zip(monkeypatch, static, "database", failing)

    def in_a_transaction(self, *args, **kwargs):
        with self._transaction():
            self._execute("DELETE FROM no_such_table")

    def plain(self, *args, **kwargs):
        self._execute("DELETE FROM no_such_table")
    monkeypatch.setattr(dbm.DB, "prune_sensor_hourly", in_a_transaction)
    monkeypatch.setattr(dbm.DB, "prune_forecasts", plain)

    code, summary = main_at(monkeypatch, H0)

    error = "UndefinedTable" if env.startswith("postgres") else "OperationalError"
    assert code == 1 and summary["errors"] == [{"zip": failing, "error": "FakeFailure"}]
    assert summary["housekeeping_errors"] == [{"table": "sensor_hourly", "error": error},
                                              {"table": "forecasts", "error": error}]
    assert summary["pruned"] == {"sensor_hourly": None, "forecasts": None, "signup_attempts": 1,
                                 "unconfirmed_subscriptions": 1}
    assert old_rows_left() == {"sensor_hourly", "forecasts"}
    out = capsys.readouterr().out
    assert own_lines(out)[-1].endswith(
        f"] exit code 1: these ZIP codes failed this hour: {failing} (FakeFailure). ZIP codes not listed "
        f"here were handled. These housekeeping steps failed: sensor_hourly ({error}), forecasts ({error}). "
        "Housekeeping steps not listed here ran.")
    assert "no_such_table" not in out and "hunter2" not in out


def test_the_exit_line_holds_when_every_zip_and_every_housekeeping_step_failed(env, static, monkeypatch, capsys):
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {})                     # current readings: the line is about the failures only

    def broken(*args, **kwargs):
        raise FakeFailure(LEAKY_MESSAGE)
    monkeypatch.setattr(R, "handle_zip", broken)
    for method in PRUNE_METHODS.values():
        monkeypatch.setattr(dbm.DB, method, broken)

    code, summary = main_at(monkeypatch, H0)

    zips = list(static["zip_index"]["zips"])
    assert code == 1
    assert summary["errors"] == [{"zip": zc, "error": "FakeFailure"} for zc in zips]
    assert summary["housekeeping_errors"] == [{"table": step, "error": "FakeFailure"} for step in PRUNE_METHODS]
    # No ZIP code and no step was left to be handled, and the line claims none was.
    failed_zips = ", ".join(f"{zc} (FakeFailure)" for zc in zips)
    failed_steps = ", ".join(f"{step} (FakeFailure)" for step in PRUNE_METHODS)
    out = capsys.readouterr().out
    assert own_lines(out)[-1].endswith(
        f"] exit code 1: these ZIP codes failed this hour: {failed_zips}. ZIP codes not listed here were "
        f"handled. These housekeeping steps failed: {failed_steps}. Housekeeping steps not listed here ran.")
    assert "Every other" not in out and "hunter2" not in out


def test_a_failure_before_the_zip_loop_still_runs_the_housekeeping(env, static, monkeypatch, capsys):
    old_rows()

    def broken_forecast(*args, **kwargs):
        raise FakeFailure(LEAKY_MESSAGE)
    monkeypatch.setattr(R, "forecast", broken_forecast)

    with pytest.raises(FakeFailure):
        run_at(H0)

    assert old_rows_left() == set()                      # the old IP hash was blanked all the same
    out = capsys.readouterr().out
    assert ("housekeeping after the failed hour, old rows: 1 readings deleted, 1 forecasts deleted, 1 sign-up "
            "records (IP hash blanked or record deleted), 1 unconfirmed sign-ups deleted") in out
    assert "] done: " not in out and "hunter2" not in out


@pytest.mark.parametrize("command", ["hourly run", "force test alert"])
def test_outside_github_actions_main_raises_the_error_so_its_traceback_shows(env, static, monkeypatch, capsys,
                                                                             command):
    # On a person's own computer the log is private: the error goes on to Python, which prints it
    # with its message and exits with code 1.
    old_rows()

    def broken(*args, **kwargs):
        raise FakeFailure(SECRET_MESSAGE)
    if command == "hourly run":                            # a failure before the ZIP loop
        monkeypatch.setattr(R, "forecast", broken)
        with pytest.raises(FakeFailure, match=re.escape(SECRET_MESSAGE)):
            main_at(monkeypatch, H0)
        assert old_rows_left() == set()                     # the housekeeping still ran first
    else:                                                  # raised after the sample went out
        monkeypatch.setenv("ALERTS_TEST_INBOX", "tester@example.com")
        monkeypatch.setattr(dbm.DB, "log_message", broken)
        with pytest.raises(FakeFailure, match=re.escape(SECRET_MESSAGE)):
            R.main(["--force-test-alert", TEST_ZIP])
    out = capsys.readouterr().out
    assert "exit code 1" not in out and "FakeFailure" not in out


# ── Sending: unreadable rows, the message log and the hour's totals ──────────
def test_unreadable_subscriptions_are_skipped_and_the_others_still_get_the_email(env, static, monkeypatch,
                                                                                 capsys):
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    affected = zips_using(static, target_sensor(static))
    zips = [{"zip": TEST_ZIP, "label": None}]
    bad_zips = subscribe("bad.zips@example.com", zips, "sensitive", "en")
    bad_language = subscribe("bad.language@example.com", zips, "sensitive", "en")
    good = subscribe("good.person@example.com", [{"zip": TEST_ZIP, "label": "Home"}], "sensitive", "en")
    with dbm.connect() as db:          # broken rows, with ids that would stand out in a log
        db._execute("UPDATE subscriptions SET zips = ?, id = ? WHERE id = ?", ('[{"zip": "75212"', 900001,
                                                                               bad_zips["id"]))
        db._execute("UPDATE subscriptions SET language = ?, id = ? WHERE id = ?", ("fr", 900002,
                                                                                   bad_language["id"]))

    code, summary = main_at(monkeypatch, H0)

    assert code == 0 and summary["errors"] == []
    assert [(s["subscription_id"], s["status"]) for s in rows("SELECT * FROM sends")] == [(good["id"], "dry_run")]
    out = capsys.readouterr().out
    assert "g***@e***.com" in out                                       # the good subscriber's email (dry run)
    # The row whose ZIP codes cannot be read is skipped for every ZIP with an alert this hour; the
    # one with an unknown language only for TEST_ZIP, its one ZIP.
    lines = own_lines(out)
    skipped = [line.split("] ", 1)[1] for line in lines if "skipped a subscription" in line]
    assert sorted(skipped) == sorted([f"{zc}: skipped a subscription that could not be read"
                                      for zc in affected] + [f"{TEST_ZIP}: skipped a subscription that "
                                                             "could not be read"])
    assert_no_subscriber_data(lines, "900001", "900002")
    for sub in (bad_zips, bad_language, good):
        for token in (sub["unsubscribe_token"], sub["confirm_token"]):
            assert token not in out
    for leak in ("900001", "900002", "bad.zips", "bad.language", "good.person"):
        assert leak not in out


def test_a_message_log_row_that_cannot_be_written_does_not_stop_the_emails(env, static, monkeypatch, capsys):
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    first = subscribe("first.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en")
    second = subscribe("second.person@example.com", [{"zip": TEST_ZIP, "label": "Home"}], "sensitive", "both")

    def log_message(self, row):
        raise FakeFailure(LEAKY_MESSAGE)
    monkeypatch.setattr(dbm.DB, "log_message", log_message)

    code, summary = main_at(monkeypatch, H0)

    # Both people got the email (dry run) and both sends were recorded, as without the failure.
    assert [(s["subscription_id"], s["status"]) for s in rows("SELECT * FROM sends ORDER BY id")] == [
        (first["id"], "dry_run"), (second["id"], "dry_run")]
    assert rows("SELECT * FROM alert_messages") == []
    out, err = capsys.readouterr()
    assert "f***@e***.com" in out and "s***@e***.com" in out
    # The ZIP is reported as failed, and the run exits with code 1.
    assert code == 1 and summary["errors"] == [{"zip": TEST_ZIP, "error": "FakeFailure"}]
    assert f"{TEST_ZIP}: failed (FakeFailure) at run_hourly.py:" in out and " in record_message" in out
    assert own_lines(out)[-1].endswith(f"] exit code 1: these ZIP codes failed this hour: {TEST_ZIP} "
                                       "(FakeFailure). ZIP codes not listed here were handled.")
    # The hour's totals count the failed ZIP's emails; its status still shows the alert.
    assert summary["emails"] == {"dry_run": 2, "sent": 0, "blocked_not_test_inbox": 0, "error": 0}
    assert "emails: 2 dry run, 0 sent, 0 blocked (not the test inbox), 0 failed" in out
    payload = rows("SELECT payload FROM alert_status WHERE zip = ?", (TEST_ZIP,))[0]["payload"]
    assert payload["status"] == "ok" and payload["active_alert"]["level"] == "orange"
    assert_no_subscriber_data(own_lines(out), first["unsubscribe_token"], second["unsubscribe_token"])
    for leak in ("hunter2", "someone@example.com", "Zz9Zz9Zz9", "first.person", "second.person"):
        assert leak not in out and leak not in err


def test_force_test_alert_sends_the_sample_before_a_message_log_error_is_raised(env, static, monkeypatch, capsys):
    monkeypatch.setenv("ALERTS_TEST_INBOX", "tester@example.com")

    def log_message(self, row):
        raise FakeFailure(LEAKY_MESSAGE)
    monkeypatch.setattr(dbm.DB, "log_message", log_message)

    with pytest.raises(FakeFailure):
        R.force_test_alert(TEST_ZIP)
    assert "t***@e***.com" in capsys.readouterr().out                  # the sample went out first (dry run)


def test_the_done_line_gives_the_hours_email_totals_and_nothing_per_zip(env, static, monkeypatch, capsys):
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    other = first_affected_zip(static)
    subs = [subscribe("sent.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en"),
            subscribe("blocked.person@example.com", [{"zip": other, "label": None}], "sensitive", "en"),
            subscribe("failing.person@example.com", [{"zip": TEST_ZIP, "label": None},
                                                     {"zip": other, "label": "Work"}], "sensitive", "en"),
            subscribe("dry.person@example.com", [{"zip": other, "label": "Home"}], "sensitive", "es")]

    def send(to, subject, html, text, headers=None):
        if to.startswith("failing."):
            raise FakeFailure(LEAKY_MESSAGE)
        status = {"sent": "sent", "blocked": "blocked_not_test_inbox"}.get(to.split(".")[0], "dry_run")
        return {"status": status, "id": "re_123" if status == "sent" else None, "error": None}
    monkeypatch.setattr(emailer, "send", send)

    code, summary = main_at(monkeypatch, H0)

    assert code == 1 and summary["errors"] == []                       # an alert nobody got is a failed run
    totals = {"dry_run": 1, "sent": 1, "blocked_not_test_inbox": 1, "error": 2}
    assert summary["emails"] == totals and summary["emails_refused"] == {"FakeFailure": 2}
    assert {k: sum(r[k] for r in summary["sends"].values()) for k in totals} == totals
    out = capsys.readouterr().out
    lines = own_lines(out)
    done = [line for line in lines if "] done: " in line]
    assert len(done) == 1
    assert "; emails: 1 dry run, 1 sent, 1 blocked (not the test inbox), 2 failed; " in done[0]
    assert not re.search(r"\b75\d{3}\b", done[0])                     # counts only, no ZIP code
    assert lines[-1].endswith("] exit code 1: 2 emails could not be sent (FakeFailure: 2); the next hours try again.")
    assert_no_subscriber_data(lines, *(s["unsubscribe_token"] for s in subs), *(s["confirm_token"] for s in subs))
    for leak in ("hunter2", "Zz9Zz9Zz9", "re_123", ".person"):
        assert leak not in out


class FakeAPIError(Exception):
    """Stands in for an error from the anthropic SDK (a timeout, a 429, a 529)."""


def test_after_one_failed_call_the_hours_other_messages_use_the_template_without_calling(env, static,
                                                                                      monkeypatch, capsys):
    """Every message of an hour shares one messages.CallGuard: the run builds one client, without
    retries, and once a call fails the later ZIPs make no call (reason api_skipped:<error>). Their
    emails still go out, with the fixed template, and one log line says so with the error's type
    only."""
    from alerts import messages as M
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    first = first_affected_zip(static)                       # handled before TEST_ZIP
    subscribe("first.person@example.com", [{"zip": first, "label": None}], "sensitive", "en")
    subscribe("second.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "es")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-a-real-key")
    built, calls = [], []

    class FakeMessages:
        def create(self, **kwargs):
            calls.append(kwargs["model"])
            raise FakeAPIError(LEAKY_MESSAGE)

    class FakeClient:
        messages = FakeMessages()

    def make_client(api_key=None, max_retries=None):
        built.append(max_retries)
        return FakeClient()

    monkeypatch.setattr(M, "make_client", make_client)
    monkeypatch.setattr(M, "ensure_cmudict", lambda force=False: True)   # never a download in a test

    summary = run_at(H0)

    assert built == [0] and len(calls) == 1                  # one client without retries, one call
    logged = rows("SELECT zip, reasons, used FROM alert_messages ORDER BY id")
    reasons = {r["zip"]: (json.loads(r["reasons"]) if isinstance(r["reasons"], str) else r["reasons"])
               for r in logged}
    assert reasons[first] == ["api_error:FakeAPIError"]
    assert reasons[TEST_ZIP] == ["api_skipped:FakeAPIError"]
    assert {r["used"] for r in logged} == {"template"}
    assert summary["errors"] == [] and summary["emails"]["dry_run"] == 2
    out = capsys.readouterr().out
    notes = [line for line in own_lines(out) if "] messages: " in line]
    assert len(notes) == 1 and notes[0].endswith(
        "messages: a call to Claude failed (FakeAPIError), so any later messages this hour used the fixed "
        "templates without calling")
    assert LEAKY_MESSAGE not in out and "sk-ant-test" not in out


def test_once_the_hours_calls_took_their_time_budget_later_messages_use_the_template(env, static, monkeypatch,
                                                                                    capsys):
    """Calls that answer, but slowly: once the hour's calls have taken the guard's budget (5 minutes)
    in all, the later ZIPs make no call (reason api_skipped:time_budget), their emails still go out
    with the fixed template, and one log line says so."""
    from alerts import messages as M
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    first = first_affected_zip(static)                       # handled before TEST_ZIP
    subscribe("first.person@example.com", [{"zip": first, "label": None}], "sensitive", "en")
    subscribe("second.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-a-real-key")
    now, calls = [0.0], []
    monkeypatch.setattr(M, "_clock", lambda: now[0])

    class Text:
        type, text = "text", "not json"

    class Reply:
        content, stop_reason, model = [Text()], "end_turn", "claude-haiku-5-5"

    class SlowMessages:
        def create(self, **kwargs):
            calls.append(kwargs["model"])
            now[0] += M.GUARD_BUDGET_S + 1                   # one slow call uses up the hour's budget
            return Reply()

    class SlowClient:
        messages = SlowMessages()

    monkeypatch.setattr(M, "make_client", lambda api_key=None, max_retries=None: SlowClient())
    monkeypatch.setattr(M, "ensure_cmudict", lambda force=False: True)   # never a download in a test

    summary = run_at(H0)

    assert len(calls) == 1
    logged = rows("SELECT zip, reasons, used FROM alert_messages ORDER BY id")
    reasons = {r["zip"]: (json.loads(r["reasons"]) if isinstance(r["reasons"], str) else r["reasons"])
               for r in logged}
    assert "invalid_json" in reasons[first]
    assert reasons[TEST_ZIP] == ["api_skipped:time_budget"]
    assert {r["used"] for r in logged} == {"template"}
    assert summary["errors"] == [] and summary["emails"]["dry_run"] == 2
    notes = [line for line in own_lines(capsys.readouterr().out) if "] messages: " in line]
    assert len(notes) == 1 and notes[0].endswith(
        "messages: this hour's calls to Claude took 5 minutes in all, so its later messages used the fixed "
        "templates without calling")


def test_once_the_hours_emails_took_their_time_budget_the_later_ones_are_not_sent(env, static, monkeypatch,
                                                                                     capsys):
    """A slow Resend: once the hour's sends have taken SEND_BUDGET_S (5 minutes) in all, the later
    emails are not handed to it. Each is counted as failed and recorded as "error", the ZIP is not
    failed for it, one log line gives how many were not sent, and the run fails."""
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    first = first_affected_zip(static)                       # handled before TEST_ZIP
    early = subscribe("first.person@example.com", [{"zip": first, "label": None}], "sensitive", "en")
    later = [subscribe(f"later{k}.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en")
             for k in range(2)]
    now, handed = [0.0], []
    monkeypatch.setattr(R, "_send_clock", lambda: now[0])

    def send(to, subject, html, text, headers=None):
        handed.append(to)
        now[0] += R.SEND_BUDGET_S + 1                        # one slow send uses up the hour's budget
        return {"status": "sent", "id": "re_1", "error": None}
    monkeypatch.setattr(emailer, "send", send)

    code, summary = main_at(monkeypatch, H0)

    assert handed == ["first.person@example.com"]            # the send that reached the budget finished
    assert code == 1 and summary["errors"] == [] and summary["emails_refused"] == {"out of time": 2}
    assert summary["emails"] == {"dry_run": 0, "sent": 1, "blocked_not_test_inbox": 0, "error": 2}
    by_sub = {r["subscription_id"]: r["status"] for r in rows("SELECT * FROM sends")}
    assert by_sub == {early["id"]: "sent", later[0]["id"]: "error", later[1]["id"]: "error"}
    notes = [line for line in own_lines(capsys.readouterr().out) if "] emails: " in line]
    assert len(notes) == 1 and notes[0].endswith(
        "emails: this hour's emails took 5 minutes to send in all, so the 2 emails after that were not sent "
        "(counted as failed)")


def test_emails_within_the_time_budget_are_all_sent_and_the_test_alert_has_no_budget(env, static, monkeypatch,
                                                                                    capsys):
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    for k in range(3):
        subscribe(f"p{k}.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en")
    now = [0.0]
    monkeypatch.setattr(R, "_send_clock", lambda: now[0])

    def send(to, subject, html, text, headers=None):
        now[0] += R.SEND_BUDGET_S / 4                        # three sends take three quarters of it
        return {"status": "sent", "id": "re_1", "error": None}
    monkeypatch.setattr(emailer, "send", send)
    summary = run_at(H0)
    assert summary["emails"]["sent"] == 3 and summary["emails"]["error"] == 0
    assert not [line for line in own_lines(capsys.readouterr().out) if "] emails: " in line]
    assert inspect.signature(R.send_alert).parameters["send_guard"].default is None   # the demo: no budget


def test_a_send_guard_says_which_limit_it_reached_first(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(R, "_send_clock", lambda: now[0])
    assert R.SendGuard().out_of_time() is False                        # no deadline, budget unused
    open_guard = R.SendGuard(deadline=200.0)
    assert open_guard.out_of_time() is False and open_guard.stopped is None
    both = R.SendGuard(spent_s=R.SEND_BUDGET_S, deadline=50.0)         # the budget is checked first
    assert both.out_of_time() is True and both.stopped == "time_budget"
    late = R.SendGuard(deadline=100.0)                                 # reaching the deadline is enough
    assert late.out_of_time() is True and late.stopped == "run_time_limit"
    now[0] = 0.0
    assert late.out_of_time() is True and late.stopped == "run_time_limit"   # once stopped, it stays stopped


def slow_forecast(monkeypatch, now: list, seconds: float) -> None:
    """The forecast takes `seconds` on the fake clock `now`, before the ZIP loop (in tests that skip
    the fetch, it stands for the fetch and the forecast together)."""
    real_forecast = R.forecast

    def forecast(*args, **kwargs):
        now[0] += seconds
        return real_forecast(*args, **kwargs)
    monkeypatch.setattr(R, "forecast", forecast)


def test_once_the_run_reaches_its_time_limit_no_more_emails_are_sent(env, static, monkeypatch, capsys):
    """The hour's work before its ZIP loop took 10.5 minutes, so its emails have 30 seconds left of
    the run's 11. Each send takes 20 s: two go out, well within the emails' own 5 minutes, and the
    third is not sent (counted as failed). One log line says why, and the run fails."""
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    subs = [subscribe(f"p{k}.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en")
            for k in range(3)]
    now, handed = [0.0], []
    monkeypatch.setattr(R, "_send_clock", lambda: now[0])
    slow_forecast(monkeypatch, now, R.RUN_BUDGET_S - 30)

    def send(to, subject, html, text, headers=None):
        handed.append(to)
        now[0] += 20.0
        return {"status": "sent", "id": "re_1", "error": None}
    monkeypatch.setattr(emailer, "send", send)

    code, summary = main_at(monkeypatch, H0)

    assert len(handed) == 2 and code == 1 and summary["errors"] == []
    assert summary["emails"] == {"dry_run": 0, "sent": 2, "blocked_not_test_inbox": 0, "error": 1}
    assert sorted(r["status"] for r in rows("SELECT * FROM sends")) == ["error", "sent", "sent"]
    assert {r["subscription_id"] for r in rows("SELECT * FROM sends")} == {s["id"] for s in subs}
    notes = [line for line in own_lines(capsys.readouterr().out) if "] emails: " in line]
    assert len(notes) == 1 and notes[0].endswith(
        "emails: the run reached its 11-minute limit, so the 1 email after that was not sent (counted as failed)")


def test_once_the_run_reaches_its_time_limit_later_messages_use_the_template(env, static, monkeypatch, capsys):
    """30 seconds are left of the run's 11 minutes when the ZIP loop starts, and the first call to
    Claude takes 40 s: the later ZIPs make no call (reason api_skipped:run_time_limit, though the
    calls took far less than their own 5 minutes), no email is sent after the limit, and the log
    says both."""
    from alerts import messages as M
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    first = first_affected_zip(static)                                 # handled before TEST_ZIP
    subscribe("first.person@example.com", [{"zip": first, "label": None}], "sensitive", "en")
    subscribe("second.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-a-real-key")
    now, calls = [0.0], []
    monkeypatch.setattr(M, "_clock", lambda: now[0])                   # one clock for both guards, as in a run
    monkeypatch.setattr(R, "_send_clock", lambda: now[0])
    slow_forecast(monkeypatch, now, R.RUN_BUDGET_S - 30)

    class Text:
        type, text = "text", "not json"

    class Reply:
        content, stop_reason, model = [Text()], "end_turn", "claude-haiku-5-5"

    class SlowMessages:
        def create(self, **kwargs):
            calls.append(kwargs["model"])
            now[0] += 40.0
            return Reply()

    class SlowClient:
        messages = SlowMessages()

    monkeypatch.setattr(M, "make_client", lambda api_key=None, max_retries=None: SlowClient())
    monkeypatch.setattr(M, "ensure_cmudict", lambda force=False: True)   # never a download in a test

    summary = run_at(H0)

    assert len(calls) == 1
    logged = rows("SELECT zip, reasons, used FROM alert_messages ORDER BY id")
    reasons = {r["zip"]: (json.loads(r["reasons"]) if isinstance(r["reasons"], str) else r["reasons"])
               for r in logged}
    assert "invalid_json" in reasons[first]
    assert reasons[TEST_ZIP] == ["api_skipped:run_time_limit"]
    assert {r["used"] for r in logged} == {"template"}
    assert summary["errors"] == [] and summary["emails"]["error"] == 2
    lines = own_lines(capsys.readouterr().out)
    assert [line.split("] ", 1)[1] for line in lines if "] messages: " in line or "] emails: " in line] == [
        "messages: the run reached its 11-minute limit, so its later messages used the fixed templates without "
        "calling",
        "emails: the run reached its 11-minute limit, so the 2 emails after that were not sent (counted as failed)"]


def test_the_runs_time_limit_counts_from_its_start_the_fetch_included(env, static, monkeypatch, capsys):
    """The run's 11 minutes count from when it starts, so the PurpleAir fetch counts too. Here the
    fetch reads every sensor in 280 s, within its own 5 minutes, and the forecast takes the rest of
    the 11 minutes and 10 seconds more: when the ZIP loop starts, no call to Claude and no email may
    start. Every message uses the template (api_skipped:run_time_limit), both emails are counted as
    failed, and the log says both."""
    from alerts import messages as M
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, 0, -1)]   # up to the hour before H0
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    target, first = target_sensor(static), first_affected_zip(static)
    subscribe("first.person@example.com", [{"zip": first, "label": None}], "sensitive", "en")
    subscribe("second.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-a-real-key")
    now, built, handed = [0.0], [], []
    monkeypatch.setattr(M, "_clock", lambda: now[0])                   # one clock for the whole run, as in a run
    monkeypatch.setattr(R, "_send_clock", lambda: now[0])
    real_fetch = R.fetch_new_hours
    monkeypatch.setattr(R, "fetch_new_hours", lambda db, sensors, t_now, **kw: real_fetch(
        db, sensors, t_now, clock=lambda: now[0], **kw))
    fetch_s = R.FETCH_BUDGET_S - 20
    n = len(R.fetch_set(static))

    def history(sid, start, end, **kw):
        now[0] += fetch_s / n
        return history_answer([H0], ORANGE_CF1 if sid == target else LOW_CF1)
    monkeypatch.setattr(pa, "history", history)
    slow_forecast(monkeypatch, now, R.RUN_BUDGET_S - fetch_s + 10)
    monkeypatch.setattr(M, "make_client", lambda api_key=None, max_retries=None: built.append(1))
    monkeypatch.setattr(M, "ensure_cmudict", lambda force=False: True)   # never a download in a test
    monkeypatch.setattr(emailer, "send", lambda to, *a, **kw: handed.append(to))

    code, summary = main_with_fetch(monkeypatch, H0)

    assert built == [] and handed == []
    assert code == 1 and summary["fetch_error"] is None and summary["errors"] == []    # 1 for the two emails
    assert summary["emails"] == {"dry_run": 0, "sent": 0, "blocked_not_test_inbox": 0, "error": 2}
    logged = rows("SELECT reasons, used FROM alert_messages")
    assert logged and {r["used"] for r in logged} == {"template"}
    assert all((json.loads(r["reasons"]) if isinstance(r["reasons"], str) else r["reasons"])
               == ["api_skipped:run_time_limit"] for r in logged)
    lines = own_lines(capsys.readouterr().out)
    assert [line.split("] ", 1)[1] for line in lines if "] messages: " in line or "] emails: " in line] == [
        "messages: the run reached its 11-minute limit, so its later messages used the fixed templates without "
        "calling",
        "emails: the run reached its 11-minute limit, so the 2 emails after that were not sent (counted as failed)"]


def test_without_a_key_a_run_past_its_limit_notes_only_the_emails(env, static, monkeypatch, capsys):
    """No ANTHROPIC_API_KEY, and the run is past its 11 minutes when the ZIP loop starts. No call
    could be made anyway, so the messages give reason no_api_key and the log has no note about the
    run's limit for them; it has one for the email not sent."""
    from alerts import messages as M
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    subscribe("only.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en")
    now = [0.0]
    monkeypatch.setattr(M, "_clock", lambda: now[0])
    monkeypatch.setattr(R, "_send_clock", lambda: now[0])
    slow_forecast(monkeypatch, now, R.RUN_BUDGET_S + 10)
    summary = run_at(H0)
    logged = rows("SELECT reasons FROM alert_messages")
    assert logged and all((json.loads(r["reasons"]) if isinstance(r["reasons"], str) else r["reasons"])
                          == ["no_api_key"] for r in logged)
    assert summary["emails"]["error"] == 1 and summary["errors"] == []
    lines = own_lines(capsys.readouterr().out)
    assert [line.split("] ", 1)[1] for line in lines if "] messages: " in line or "] emails: " in line] == [
        "emails: the run reached its 11-minute limit, so the 1 email after that was not sent (counted as failed)"]


def test_the_run_ends_within_about_13_of_the_jobs_20_minutes():
    """The arithmetic behind RUN_BUDGET_S. The fetch (its limit, then one sensor's tries) and the
    weather request (its two tries) end before the run's limit. After the limit no call to Claude
    and no email starts; only one already under way finishes. So the run ends within about 13
    minutes, and the job's 20 (alerts_hourly.yml) also cover its setup steps."""
    from alerts import emailer as E
    from alerts import messages as M
    fetch = (R.FETCH_BUDGET_S + pa.MIN_SECONDS_BETWEEN_HISTORY_CALLS + 3 * R.FETCH_TIMEOUT_S
             + sum(R.FETCH_RETRY_DELAYS))
    wx = inspect.signature(W.current_for_cells).parameters
    weather = (len(wx["delays"].default) + 1) * wx["timeout"].default + sum(wx["delays"].default)
    assert fetch + weather < R.RUN_BUDGET_S
    one_send = (E.RETRIES_ON_429 + 1) * E.TIMEOUT_S + E.RETRIES_ON_429 * E.MAX_WAIT_S
    assert R.RUN_BUDGET_S + max(one_send, M.LLM_TIMEOUT_S) <= 13 * 60
    workflow = (C.ROOT.parent / ".github" / "workflows" / "alerts_hourly.yml").read_text()
    run_job = re.search(r"(?ms)^  run:\n(.*?)(?=^  \S|\Z)", workflow).group(1)
    assert re.findall(r"(?m)^    timeout-minutes: (\d+)$", run_job) == ["20"]


def test_a_run_without_failed_calls_prints_no_note_about_them(env, static, monkeypatch, capsys):
    """With no API key no call is made (reason no_api_key), the guard never trips, and the log has
    no line about failed calls."""
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})
    subscribe("only.person@example.com", [{"zip": TEST_ZIP, "label": None}], "sensitive", "en")
    run_at(H0)
    logged = rows("SELECT reasons FROM alert_messages")
    assert logged and all("no_api_key" in str(r["reasons"]) for r in logged)
    assert not [line for line in own_lines(capsys.readouterr().out) if "] messages: " in line]


# ── GitHub Actions, whose logs are public ────────────────────────────────────
@pytest.fixture
def actions(env, monkeypatch):
    """As in a GitHub Actions step, where GitHub sets GITHUB_ACTIONS=true: the emailer then prints
    each distinct dry-run email once, with no recipient. No email is remembered as printed before
    or after the test."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    emailer.forget_printed()
    yield env
    emailer.forget_printed()


def printed_emails(out: str) -> list[str]:
    """The dry-run emails in printed output, one string each: the "[alerts] DRY RUN" line and the
    indented lines under it (to, subject and text)."""
    emails = []
    for part in out.split("[alerts] DRY RUN")[1:]:
        head, *rest = part.split("\n")
        body = []
        for line in rest:
            if not line.startswith("  "):
                break
            body.append(line)
        emails.append("\n".join(["[alerts] DRY RUN" + head, *body]))
    return emails


def test_in_github_actions_the_hour_shows_no_subscriber_and_each_email_once(actions, static, capsys):
    hours = [H0 - k * 3600 for k in range(R.FETCH_HOURS - 1, -1, -1)]
    write_hours(static, hours, {h: ORANGE_CF1 for h in hours})                # an orange alert for TEST_ZIP
    plain = [{"zip": TEST_ZIP, "label": None}]
    people = {                         # address: (zips, level, language), all confirmed
        "twin.one@mail.test": (plain, "sensitive", "en"),
        "twin.two@other.test": (plain, "sensitive", "en"),                   # the same email as twin.one
        "labelled.reader@mail.test": ([{"zip": TEST_ZIP, "label": "Home"}], "sensitive", "en"),
        "spanish.reader@mail.test": (plain, "sensitive", "es"),
        "red.only@mail.test": (plain, "everyone", "en"),                     # no orange alerts
    }
    made = {address: subscribe(address, *choices) for address, choices in people.items()}
    subs = {}
    with dbm.connect() as db:          # ids that would stand out in the output
        for n, (address, sub) in enumerate(made.items()):
            db._execute("UPDATE subscriptions SET id = ? WHERE id = ?", (910001 + n, sub["id"]))
            subs[address] = {**sub, "id": 910001 + n}
    assert C.dry_run() and emailer.in_github_actions()

    summary = run_at(H0)

    # The four recipients each got the alert (dry run), and the hour's totals count all four.
    recipients = [address for address in people if address != "red.only@mail.test"]
    assert summary["errors"] == []
    assert {"zip": TEST_ZIP, "level": "orange", "kind": "sensor_first"} in summary["alerts"]
    assert sorted((s["subscription_id"], s["status"]) for s in rows("SELECT * FROM sends")) == sorted(
        (subs[address]["id"], "dry_run") for address in recipients)
    assert summary["emails"] == {"dry_run": 4, "sent": 0, "blocked_not_test_inbox": 0, "error": 0}
    out, err = capsys.readouterr()
    done = [line for line in own_lines(out) if "] done: " in line]
    assert len(done) == 1 and "; emails: 4 dry run, 0 sent, 0 blocked (not the test inbox), 0 failed; " in done[0]
    # Three distinct emails, each printed once and with no recipient: the twins' email only once.
    emails = printed_emails(out)
    assert len(emails) == 3 and len(set(emails)) == 3
    assert all("\n  to:      (not shown in GitHub Actions logs)\n" in e and "token=***" in e for e in emails)
    place, place_es = static["zip_index"]["zips"][TEST_ZIP]["label"], static["zip_index"]["zips"][TEST_ZIP]["label_es"]
    first_lines = sorted(re.search(r"\n    (.+)\n    (?:The air is unhealthy for sensitive groups now|"
                                   r"El aire es insalubre para grupos sensibles ahora)\n", e).group(1) for e in emails)
    assert first_lines == sorted([f"Air alert for {place}", f"Air alert for {place} (Home)", f"Alerta del aire para {place_es}"])
    # Nothing printed points to a subscriber: no address, not even masked, no token and no id.
    for text in (out, err):
        assert "@" not in text
        assert text.count("***") == text.count("token=***")                 # *** only for hidden tokens
        for address, sub in subs.items():
            local, domain = address.split("@")
            assert local not in text and domain not in text
            for secret in (sub["unsubscribe_token"], sub["confirm_token"], str(sub["id"])):
                assert secret not in text


HIDDEN_UNCONFIRMED = "unconfirmed sign-ups deleted (count not shown in public logs)"


def done_text(out: str) -> str:
    """The one done line in this output, without its time."""
    done = [line for line in own_lines(out) if "] done: " in line]
    assert len(done) == 1
    return done[0].split("] ", 1)[1]


@pytest.mark.parametrize("in_actions", [True, False], ids=["github_actions", "private_log"])
def test_only_a_private_log_counts_the_unconfirmed_sign_ups_deleted(env, monkeypatch, capsys, in_actions):
    # Someone signs up another person's address just after an hourly run. 7 days later the run
    # deletes that sign-up if the address was new or unconfirmed, and nothing if it was already
    # confirmed (a sign-up for a confirmed address leaves it confirmed). In the public log the
    # done line must read the same either way.
    if in_actions:
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
    zips = [{"zip": TEST_ZIP, "label": None}]
    new_address = subscribe("new.address@example.com", zips, "sensitive", "en", confirmed=False)
    set_times(new_address["id"], updated_at=CLOCK - 7 * DAY - 60)
    deleted = run_at(H0)
    when_new = done_text(capsys.readouterr().out)
    confirmed = subscribe("confirmed.address@example.com", zips, "sensitive", "en")
    set_times(confirmed["id"], updated_at=CLOCK - 7 * DAY - 60)
    kept = run_at(H0)
    when_confirmed = done_text(capsys.readouterr().out)

    # The summary keeps the number either way.
    assert deleted["pruned"]["unconfirmed_subscriptions"] == 1 and kept["pruned"]["unconfirmed_subscriptions"] == 0
    assert [r["id"] for r in rows("SELECT id FROM subscriptions")] == [confirmed["id"]]
    others = "0 readings deleted, 0 forecasts deleted, 0 sign-up records (IP hash blanked or record deleted)"
    if in_actions:
        assert when_new == when_confirmed
        assert when_new.endswith(f"; old rows: {others}, {HIDDEN_UNCONFIRMED}")
    else:
        assert when_new.endswith(f"; old rows: {others}, 1 unconfirmed sign-ups deleted")
        assert when_confirmed.endswith(f"; old rows: {others}, 0 unconfirmed sign-ups deleted")

    # A failed step is named as failed in either log.
    def broken(*args, **kwargs):
        raise FakeFailure(LEAKY_MESSAGE)
    monkeypatch.setattr(dbm.DB, "prune_unconfirmed", broken)
    failed = run_at(H0)
    assert failed["pruned"]["unconfirmed_subscriptions"] is None
    assert done_text(capsys.readouterr().out).endswith(f"; old rows: {others}, unconfirmed_subscriptions failed")


@pytest.mark.parametrize("where", ["database", "forecast"])
def test_in_github_actions_a_failure_before_the_zip_loop_is_one_line_without_its_message(actions, static,
                                                                                         monkeypatch, capsys,
                                                                                         where):
    old_rows()
    real_connect = dbm.connect

    def broken(*args, **kwargs):
        raise FakeFailure(SECRET_MESSAGE)
    if where == "database":                                # as when the database cannot be reached
        monkeypatch.setattr(dbm, "connect", broken)
    else:
        monkeypatch.setattr(R, "forecast", broken)

    code, summary = main_at(monkeypatch, H0)
    monkeypatch.setattr(dbm, "connect", real_connect)      # for the checks below

    assert code == 1 and summary is None
    out, err = capsys.readouterr()
    assert_no_secret(out, err)
    call = "db = dbm.connect()" if where == "database" else "fc = forecast("
    assert failure_line(out) == (f"exit code 1: the hourly run failed (FakeFailure) at "
                                 f"run_hourly.py:{line_of(REAL_RUN, call)} in run")
    if where == "database":                                # nothing could run without the database
        assert old_rows_left() == set(PRUNE_METHODS)
    else:                                                  # the housekeeping still ran first
        assert old_rows_left() == set()
        assert ("housekeeping after the failed hour, old rows: 1 readings deleted, 1 forecasts deleted, "
                f"1 sign-up records (IP hash blanked or record deleted), {HIDDEN_UNCONFIRMED}") in out


def test_in_github_actions_a_real_database_error_is_one_line_without_its_message(actions, monkeypatch, capsys,
                                                                               tmp_path):
    # A database that cannot be opened, with the engine's own error, whose message names the
    # database file, or the database, host and port.
    if actions.startswith("sqlite"):
        blocker = tmp_path / "not_a_folder"                 # a file where the database's folder should be
        blocker.write_text("")
        url, secrets = f"sqlite:///{blocker}/alerts.db", ["not_a_folder", str(tmp_path)]
        error, opener = "FileExistsError", "_connect_sqlite"
    else:
        url = urlunsplit(urlsplit(PG_URL)._replace(path="/no_such_database_abcdef"))
        secrets = ["no_such_database_abcdef", urlsplit(PG_URL).hostname, str(urlsplit(PG_URL).port)]
        error, opener = "OperationalError", "_connect_postgres"
    monkeypatch.setenv("DATABASE_URL", url)

    code, summary = main_at(monkeypatch, H0)

    assert code == 1 and summary is None
    out, err = capsys.readouterr()
    lines = own_lines(out)
    assert len(lines) == 1 and re.fullmatch(
        rf"\[\d\d:\d\d:\d\d\] exit code 1: the hourly run failed \({error}\) at run_hourly\.py:\d+ in run > "
        rf"db\.py:\d+ in connect > db\.py:\d+ in {opener}", lines[0]), lines
    for text in (out, err):
        assert "Traceback" not in text
        for secret in secrets:
            assert secret not in text


@pytest.mark.parametrize("where", ["database", "message log"])
def test_in_github_actions_an_error_in_force_test_alert_is_one_line_without_its_message(actions, static,
                                                                                       monkeypatch, capsys, where):
    monkeypatch.setenv("ALERTS_TEST_INBOX", "tester@example.com")

    def broken(*args, **kwargs):
        raise FakeFailure(SECRET_MESSAGE)
    if where == "database":
        monkeypatch.setattr(dbm, "connect", broken)
    else:                                                  # raised after the sample went out
        monkeypatch.setattr(dbm.DB, "log_message", broken)

    assert R.main(["--force-test-alert", TEST_ZIP]) == 1

    out, err = capsys.readouterr()
    assert_no_secret(out, err)
    assert "tester" not in out + err
    test_alert, send = R.force_test_alert, R.send_alert
    if where == "database":
        place = f"run_hourly.py:{line_of(test_alert, 'db = dbm.connect()')} in force_test_alert"
        assert printed_emails(out) == []
    else:
        place = (f"run_hourly.py:{line_of(test_alert, 'r = send_alert(')} in force_test_alert > "
                 f"run_hourly.py:{line_of(send, 'raise first_error[0]')} in send_alert > "
                 f"run_hourly.py:{line_of(send, 'db.log_message(row)')} in record_message")
        emails = printed_emails(out)                       # the sample (dry run), with no recipient
        assert len(emails) == 1 and "\n  to:      (not shown in GitHub Actions logs)\n" in emails[0]
    assert failure_line(out) == f"exit code 1: --force-test-alert failed (FakeFailure) at {place}"


def test_in_github_actions_keyboard_interrupt_and_system_exit_still_stop_the_job(actions, static, monkeypatch,
                                                                                capsys):
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr(R, "forecast", interrupted)
    with pytest.raises(KeyboardInterrupt):
        main_at(monkeypatch, H0)

    def exits(*args, **kwargs):
        raise SystemExit(3)
    monkeypatch.setattr(R, "forecast", exits)
    with pytest.raises(SystemExit) as info:
        main_at(monkeypatch, H0)
    assert info.value.code == 3
    # --force-test-alert's own checks stop it with their message, as before.
    with pytest.raises(SystemExit, match="five-digit"):
        R.main(["--force-test-alert", "7521"])
    with pytest.raises(SystemExit, match="ALERTS_TEST_INBOX"):
        R.main(["--force-test-alert", TEST_ZIP])
    assert "exit code 1" not in capsys.readouterr().out


@pytest.mark.parametrize("while_handling", ["a failed hour", "a failed ZIP"])
@pytest.mark.parametrize("in_actions", [True, False], ids=["github_actions", "private_log"])
def test_an_interrupt_while_an_error_is_handled_never_shows_that_error_in_github_actions(env, static, monkeypatch,
                                                                                        capsys, while_handling,
                                                                                        in_actions):
    # Ctrl-C, or a SIGINT (which a cancelled job can get), arrives as KeyboardInterrupt. One that comes while
    # an error is being handled still stops the job, but Python would print that error with it, message and
    # all. In the public log it must not; on a person's own computer the whole chain still shows.
    if in_actions:
        monkeypatch.setenv("GITHUB_ACTIONS", "true")

    def broken(*args, **kwargs):
        raise FakeFailure(SECRET_MESSAGE)

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt
    if while_handling == "a failed hour":       # during the housekeeping after a failure before the ZIP loop
        monkeypatch.setattr(R, "forecast", broken)
        monkeypatch.setattr(dbm.DB, "prune_forecasts", interrupted)
    else:                                       # while the first ZIP's status is written after its failure
        monkeypatch.setattr(R, "handle_zip", broken)
        monkeypatch.setattr(R, "status_after_failure", interrupted)

    with pytest.raises(KeyboardInterrupt) as info:
        main_at(monkeypatch, H0)
    log_lines = capsys.readouterr().out
    sys.__excepthook__(type(info.value), info.value, info.value.__traceback__)     # what Python prints
    printed = capsys.readouterr().err

    assert_no_secret(log_lines)                 # the log lines name an exception by its type only
    assert "exit code 1" not in log_lines and "] done: " not in log_lines
    assert printed.startswith("Traceback") and printed.rstrip().endswith("KeyboardInterrupt")
    shown = [piece in printed for piece in (f"FakeFailure: {SECRET_MESSAGE}", "postgres.abcdef",
                                            "During handling of the above exception")]
    assert shown == ([False] * 3 if in_actions else [True] * 3)


def test_force_test_alert_passes_over_an_unconfirmed_sign_up_for_the_test_inbox(actions, static, monkeypatch,
                                                                                capsys):
    # Anyone who knows the test inbox's address can sign it up, with any choices. In GitHub Actions the sample
    # is printed in the public log (dry run), so with only an unconfirmed sign-up it must read exactly as with
    # none: both languages, no label, no unsubscribe token. (A confirmed subscription's own choices are used,
    # as test_force_test_alert_goes_to_the_test_inbox_only checks.)
    monkeypatch.setenv("ALERTS_TEST_INBOX", "tester@example.com")
    assert R.main(["--force-test-alert", TEST_ZIP]) == 0
    when_new = printed_emails(capsys.readouterr().out)
    emailer.forget_printed()                    # so the same sample is printed again
    subscribe("tester@example.com", [{"zip": TEST_ZIP, "label": "Other"}], "sensitive", "es", confirmed=False)
    assert R.main(["--force-test-alert", TEST_ZIP]) == 0
    when_unconfirmed = printed_emails(capsys.readouterr().out)

    assert len(when_new) == 1 and when_unconfirmed == when_new
    sample = when_new[0]
    assert "\n  subject: [Test] / [Prueba] " in sample
    # The headline follows the place's line with nothing added to it: no label.
    assert (f"\n    Air alert for {static['zip_index']['zips'][TEST_ZIP]['label']}\n    60% chance the air becomes unhealthy for "
            "sensitive groups by ") in sample
    assert "\n    Español\n" in sample and "token=" not in sample
