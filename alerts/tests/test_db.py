"""Storage (alerts/db.py) on SQLite, and on Postgres when TEST_DATABASE_URL is set.

The Postgres runs use a fresh schema each (dropped afterwards), never the tables of the database
TEST_DATABASE_URL points to. Example: TEST_DATABASE_URL=postgresql://localhost/postgres.
"""
import json
import math
import os
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from alerts import config as C
from alerts import db as dbm

H = 3600
T0 = 1_766_300_400                        # 2025-12-21T07:00:00Z, the start of a UTC hour
PG_URL = os.environ.get("TEST_DATABASE_URL", "").strip()


@pytest.fixture(params=["sqlite", "postgres"])
def database(request, tmp_path):
    if request.param == "sqlite":
        d = dbm.connect(f"sqlite:///{tmp_path / 'alerts.db'}")
        d.init()
        yield d
        d.close()
        return
    if not PG_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    import psycopg
    schema = "alerts_test_" + uuid.uuid4().hex[:12]
    with psycopg.connect(PG_URL, autocommit=True) as admin:
        admin.execute(f'CREATE SCHEMA "{schema}"')
    sep = "&" if "?" in PG_URL else "?"
    d = dbm.connect(f"{PG_URL}{sep}options=-csearch_path%3D{schema}")
    try:
        d.init()
        yield d
    finally:
        d.close()
        with psycopg.connect(PG_URL, autocommit=True) as admin:
            admin.execute(f'DROP SCHEMA "{schema}" CASCADE')


def _tables(d) -> set:
    if d.kind == "sqlite":
        rows = d._all("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
    else:
        rows = d._all("SELECT table_name AS name FROM information_schema.tables "
                      "WHERE table_schema = current_schema()")
    return {r["name"] for r in rows}


def _sub(email_hash="h1", **over):
    row = {"email_enc": "enc-" + email_hash, "email_hash": email_hash,
           "zips": [{"zip": "75212", "label": "Home"}, {"zip": "75216", "label": None}],
           "language": "both", "level": "sensitive", "is_adult": True,
           "confirm_token": "confirm-" + email_hash, "unsubscribe_token": "unsub-" + email_hash}
    row.update(over)
    return row


# ── Schema ───────────────────────────────────────────────────────────────────
def test_init_creates_every_table_and_is_idempotent(database):
    assert set(dbm.TABLES) <= _tables(database)
    database.init()
    database.init()
    assert set(dbm.TABLES) <= _tables(database)


def test_sqlite_runs_in_wal_mode_with_foreign_keys_off(tmp_path):
    d = dbm.connect(f"sqlite:///{tmp_path / 'x.db'}")
    try:
        assert d._all("PRAGMA journal_mode")[0]["journal_mode"] == "wal"
        assert d._all("PRAGMA foreign_keys")[0]["foreign_keys"] == 0
    finally:
        d.close()


def _parse_schema(sql: str) -> dict:
    """{table: (columns in order, {("pk"|"unique", columns)})} from CREATE TABLE statements."""
    sql = re.sub(r"--[^\n]*", "", sql)
    out = {}
    for m in re.finditer(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", sql, re.S):
        cols, keys = [], set()
        for line in m.group(2).split("\n"):
            line = line.strip().rstrip(",")
            if not line:
                continue
            head = line.split()[0].upper()
            if head in ("PRIMARY", "UNIQUE"):
                inner = re.search(r"\((.*)\)", line).group(1)
                keys.add(("pk" if head == "PRIMARY" else "unique", tuple(c.strip() for c in inner.split(","))))
                continue
            name = line.split()[0]
            cols.append(name)
            if "PRIMARY KEY" in line.upper():
                keys.add(("pk", (name,)))
            elif re.search(r"\bUNIQUE\b", line.upper()):
                keys.add(("unique", (name,)))
        out[m.group(1)] = (cols, keys)
    return out


def test_sqlite_and_postgres_schemas_match():
    sqlite_schema = _parse_schema(dbm.SCHEMA_SQLITE)
    pg_schema = _parse_schema(dbm.SCHEMA_POSTGRES_PATH.read_text(encoding="utf-8"))
    assert set(sqlite_schema) == set(pg_schema) == set(dbm.TABLES)
    assert sqlite_schema == pg_schema
    # The contract's unique keys.
    assert ("unique", ("email_hash",)) in pg_schema["subscriptions"][1]
    assert ("unique", ("confirm_token",)) in pg_schema["subscriptions"][1]
    assert ("unique", ("unsubscribe_token",)) in pg_schema["subscriptions"][1]
    assert ("pk", ("sensor_index", "time_utc")) in pg_schema["sensor_hourly"][1]
    assert ("pk", ("sensor_index",)) in pg_schema["sensor_fetch_tries"][1]
    assert ("pk", ("time_utc", "sensor_index")) in pg_schema["forecasts"][1]
    assert ("unique", ("zip", "level", "hour_utc")) in pg_schema["alerts"][1]
    assert ("unique", ("alert_id", "subscription_id")) in pg_schema["sends"][1]
    assert ("pk", ("zip",)) in pg_schema["alert_status"][1]
    # No column stores a name, an address or coordinates.
    columns = {c for cols, _ in pg_schema.values() for c in cols}
    assert not columns & {"name", "first_name", "last_name", "address", "street", "lat", "lon",
                          "latitude", "longitude", "email"}


def test_sqlite_tables_have_the_parsed_columns(tmp_path):
    d = dbm.connect(f"sqlite:///{tmp_path / 'x.db'}")
    try:
        d.init()
        for table, (cols, _) in _parse_schema(dbm.SCHEMA_SQLITE).items():
            assert [r["name"] for r in d._all(f"PRAGMA table_info({table})")] == cols
    finally:
        d.close()


def test_postgres_schema_locks_out_the_public_roles():
    sql = dbm.SCHEMA_POSTGRES_PATH.read_text(encoding="utf-8")
    for table in dbm.TABLES:
        assert f"CREATE TABLE IF NOT EXISTS {table} (" in sql
        assert re.search(rf"ALTER TABLE {table}\s+ENABLE ROW LEVEL SECURITY;", sql)
        assert f"'{table}'" in sql                       # in the REVOKE loop
    assert "CREATE POLICY" not in sql.upper()            # no policy on purpose
    assert "pg_roles" in sql and "REVOKE ALL ON TABLE" in sql and "'anon', 'authenticated'" in sql
    assert "\u2014" not in sql


# ── Connecting ───────────────────────────────────────────────────────────────
def test_connect_url_forms(tmp_path, monkeypatch):
    absolute = tmp_path / "abs" / "a.db"
    with dbm.connect(f"sqlite:///{absolute}") as d:       # sqlite:////abs/... -> absolute path
        assert d.kind == "sqlite"
    assert absolute.exists()

    monkeypatch.chdir(tmp_path)
    with dbm.connect("sqlite:///rel/b.db"):              # sqlite:///rel/... -> relative path
        pass
    assert (tmp_path / "rel" / "b.db").exists()

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'env.db'}")
    with dbm.connect():
        pass
    assert (tmp_path / "env.db").exists()

    monkeypatch.delenv("DATABASE_URL")
    monkeypatch.setattr(C, "DATA", tmp_path / "data")
    assert dbm.default_sqlite_path() == tmp_path / "data" / "alerts.db"
    with dbm.connect() as d:                             # unset: the default file, folder created
        d.init()
    assert (tmp_path / "data" / "alerts.db").exists()

    with dbm.connect("sqlite://") as d:                  # in memory
        d.init()
        assert "subscriptions" in _tables(d)


def test_connect_rejects_other_urls_without_echoing_them():
    with pytest.raises(ValueError) as info:
        dbm.connect("mysql://user:SECRETPW@host/db")
    assert "SECRETPW" not in str(info.value)
    with pytest.raises(ValueError) as info:
        dbm.connect("user:SECRETPW@host/db")
    assert "SECRETPW" not in str(info.value)
    with pytest.raises(ValueError):
        dbm.connect("sqlite://host/x.db")


def test_repr_does_not_show_the_url(tmp_path):
    with dbm.connect(f"sqlite:///{tmp_path / 'x.db'}") as d:
        assert repr(d) == "<alerts.db.DB sqlite>"


# ── Hourly data ──────────────────────────────────────────────────────────────
def test_sensor_hourly_upsert_and_reads(database):
    rows = [
        {"sensor_index": 1, "time_utc": T0, "pm25_cf_1_a": 10.0, "pm25_cf_1_b": 11.0, "humidity": 40},
        {"sensor_index": 1, "time_utc": T0 + H, "pm25_cf_1_a": 12.5, "pm25_cf_1_b": 13.5, "humidity": 41.0},
        {"sensor_index": 2, "time_utc": T0, "pm25_cf_1_a": float("nan"), "pm25_cf_1_b": None,
         "humidity": np.float32(55.0)},
    ]
    assert database.upsert_sensor_hourly(rows) == 3
    assert database.upsert_sensor_hourly([]) == 0
    # A refetch of the same hour replaces it.
    assert database.upsert_sensor_hourly([{"sensor_index": 1, "time_utc": T0, "pm25_cf_1_a": 20.0,
                                           "pm25_cf_1_b": 21.0, "humidity": 42.0}]) == 1
    got = database.sensor_hourly_since(T0)
    assert [(r["sensor_index"], r["time_utc"]) for r in got] == [(1, T0), (1, T0 + H), (2, T0)]
    assert got[0]["pm25_cf_1_a"] == pytest.approx(20.0) and got[0]["humidity"] == pytest.approx(42.0)
    assert got[2]["pm25_cf_1_a"] is None and got[2]["pm25_cf_1_b"] is None    # NaN stored as missing
    assert got[2]["humidity"] == pytest.approx(55.0)
    assert all(isinstance(r["time_utc"], int) and r["fetched_at"].endswith("Z") for r in got)
    assert [r["time_utc"] for r in database.sensor_hourly_since(T0 + H)] == [T0 + H]
    assert database.latest_sensor_hours() == {1: T0 + H, 2: T0}


def test_prune_sensor_hourly_keeps_seven_days(database):
    now = T0 + 30 * 24 * H
    database.upsert_sensor_hourly([
        {"sensor_index": 1, "time_utc": now - 8 * 24 * H, "pm25_cf_1_a": 1, "pm25_cf_1_b": 1, "humidity": 1},
        {"sensor_index": 1, "time_utc": now - 7 * 24 * H, "pm25_cf_1_a": 1, "pm25_cf_1_b": 1, "humidity": 1},
        {"sensor_index": 1, "time_utc": now - 6 * 24 * H, "pm25_cf_1_a": 1, "pm25_cf_1_b": 1, "humidity": 1},
    ])
    assert database.prune_sensor_hourly(7, now=now) == 1
    assert [r["time_utc"] for r in database.sensor_hourly_since(0)] == [now - 7 * 24 * H, now - 6 * 24 * H]


def test_sensor_fetch_tries_round_trip(database):
    """The number of each sensor's last fetch try: a later try replaces it, the other sensors keep
    theirs, and the numbers only grow (BIGINT on Postgres)."""
    assert database.sensor_fetch_tries() == {}
    assert database.record_sensor_fetch_tries([]) == 0
    assert database.record_sensor_fetch_tries([(7, 0), (3, 1), (9, 2)]) == 3
    assert database.sensor_fetch_tries() == {7: 0, 3: 1, 9: 2}
    assert database.record_sensor_fetch_tries([(3, 3), (11, 4)]) == 2
    assert database.sensor_fetch_tries() == {7: 0, 3: 3, 9: 2, 11: 4}
    database.record_sensor_fetch_tries([(7, 2**40)])
    assert database.sensor_fetch_tries()[7] == 2**40


def test_keys_must_be_whole_utc_hours(database):
    with pytest.raises(ValueError, match="start of a UTC hour"):
        database.upsert_sensor_hourly([{"sensor_index": 1, "time_utc": T0 + 60}])
    with pytest.raises(ValueError):
        database.upsert_forecasts([{"sensor_index": 1, "time_utc": T0 + 0.5}])
    with pytest.raises(ValueError):
        database.insert_alert("75212", "orange", T0 + 1, "forecast", {})


def test_upsert_forecasts(database):
    assert database.upsert_forecasts([
        {"time_utc": T0, "sensor_index": 1, "nowcast": 18.2, "pm25": 17.0, "prob": np.float64(0.07),
         "model_version": "v1"},
        {"time_utc": T0, "sensor_index": 2, "nowcast": None, "pm25": None, "prob": None, "model_version": "v1"},
    ]) == 2
    assert database.upsert_forecasts([{"time_utc": T0, "sensor_index": 1, "nowcast": 40.0, "pm25": 41.0,
                                       "prob": 0.9, "model_version": "v2"}]) == 1
    rows = database._all("SELECT * FROM forecasts ORDER BY sensor_index")
    assert [(r["sensor_index"], r["model_version"]) for r in rows] == [(1, "v2"), (2, "v1")]
    assert rows[0]["prob"] == pytest.approx(0.9) and rows[1]["prob"] is None


# ── Alerts ───────────────────────────────────────────────────────────────────
def test_insert_alert_is_idempotent_and_queries(database):
    first = database.insert_alert("75212", "orange", T0, "forecast", {"prob": 0.44, "nan": float("nan")})
    assert isinstance(first, int)
    assert database.insert_alert("75212", "orange", T0, "sensor_first", {}) is None     # same key: no-op
    red = database.insert_alert("75212", "red", T0 + H, "sensor_first", {"nowcast": 60.1})
    database.insert_alert("75212", "improving", T0 + 3 * H, "improving", {})
    database.insert_alert("75216", "orange", T0 + 2 * H, "forecast", {})

    last = database.last_alert("75212", ("orange",))
    assert last["id"] == first and last["kind"] == "forecast"
    assert last["trigger"] == {"prob": 0.44, "nan": None}                # JSON parsed, NaN as null
    assert database.last_alert("75212", ("orange", "red", "purple"))["id"] == red
    assert database.last_alert("75212", "red")["id"] == red               # one level as a string
    assert database.last_alert("75212", ()) is None
    assert database.last_alert("99999", ("orange",)) is None
    assert [a["level"] for a in database.alerts_since("75212", T0 + H)] == ["red", "improving"]
    assert [a["level"] for a in database.alerts_since("75212", 0)] == ["orange", "red", "improving"]
    assert database.insert_alert("75212", "test", T0, "forecast", {"forced": True}) is not None
    with pytest.raises(ValueError, match="unknown alert level"):
        database.insert_alert("75212", "Orange", T0, "forecast", {})


def test_log_message_round_trip(database):
    row = {"alert_id": np.int64(5), "zip": "75212", "level": "orange", "kind": "forecast",
           "model": "claude-haiku-5-5", "inputs": {"place": "West Dallas", "p": np.float32(0.5)},
           "raw_output": '{"en": "x"}', "passed": np.bool_(False), "reasons": ["digits", "too_long"],
           "used": "template", "en": "English text", "es": "Texto en español"}
    first = database.log_message(row)
    second = database.log_message({"zip": "75216", "passed": True, "used": "ai", "reasons": []})
    assert isinstance(first, int) and second > first
    newest, oldest = database.recent_messages(10)
    assert newest["id"] == second and newest["alert_id"] is None and newest["passed"] is True
    assert oldest["alert_id"] == 5 and oldest["passed"] is False
    assert oldest["inputs"] == {"place": "West Dallas", "p": 0.5}
    assert oldest["reasons"] == ["digits", "too_long"] and oldest["es"] == "Texto en español"
    assert oldest["created_at"].endswith("Z")
    assert [m["id"] for m in database.recent_messages(1)] == [second]
    with pytest.raises(ValueError, match="unknown alert_messages columns"):
        database.log_message({"zip": "75212", "language": "en"})


def test_record_send_once_per_alert_and_subscriber(database):
    assert database.record_send(1, 7, "en", "sent", "re_1") is True
    assert database.record_send(1, 7, "en", "sent", "re_9") is False           # already recorded
    assert database.record_send(1, 8, "both", "sent", "re_2") is True
    assert database.record_send(2, 7, "es", "blocked_not_test_inbox") is True
    assert database.record_send(3, None, "en", "dry_run") is True              # demo sends: no subscriber
    assert database.record_send(3, None, "en", "dry_run") is True
    with pytest.raises(ValueError, match="unknown send status"):
        database.record_send(4, 7, "en", "bounced")
    rows = database._all("SELECT * FROM sends ORDER BY id")
    assert [r["provider_id"] for r in rows] == ["re_1", "re_2", None, None, None]


def test_a_send_that_failed_is_replaced_by_the_next_try(database):
    assert database.record_send(1, 7, "en", "error") is True
    assert database.record_send(1, 7, "en", "error") is True                   # failed again
    assert database.record_send(1, 7, "es", "sent", "re_1") is True            # sent an hour later
    assert database.record_send(1, 7, "en", "error") is False                  # it went out: this stays
    [row] = database._all("SELECT * FROM sends")
    assert (row["status"], row["provider_id"], row["language"]) == ("sent", "re_1", "es")


def test_the_email_that_told_a_reader_most_is_the_one_on_record(database):
    def row():
        [r] = database._all("SELECT * FROM sends")
        return r["status"], r["severity"], r["provider_id"]
    assert database.record_send(1, 7, "en", "sent", "re_1", 1) is True         # orange now
    assert database.record_send(1, 7, "en", "sent", "re_2", 1) is False
    assert database.record_send(1, 7, "en", "sent", "re_3", 0) is False        # a chance says less
    assert database.record_send(1, 7, "en", "error", None, 2) is False         # red, but it did not go out
    assert row() == ("sent", 1, "re_1")
    assert database.record_send(1, 7, "en", "sent", "re_4", 2) is True
    assert row() == ("sent", 2, "re_4")
    # One that was only printed or held back gives way to one that went out, whatever it said.
    database._execute("UPDATE sends SET status = 'blocked_not_test_inbox', severity = 3")
    assert database.record_send(1, 7, "en", "sent", "re_5", 1) is True
    assert row() == ("sent", 1, "re_5")


def test_told_lists_who_got_an_email_that_said_the_air_is_this_bad(database):
    hour = 1_766_300_400
    old = database.insert_alert("75212", "orange", hour - 5 * 3600, "forecast", {})
    now = database.insert_alert("75212", "red", hour, "sensor_first", {})
    note = database.insert_alert("75212", "improving", hour, "improving", {})
    other = database.insert_alert("75216", "red", hour, "sensor_first", {})
    for alert, sub, status, severity in (
            (old, 1, "sent", 0), (now, 2, "sent", 2), (now, 3, "dry_run", 2), (now, 4, "blocked_not_test_inbox", 2),
            (now, 5, "error", 2), (now, None, "sent", 2), (now, 6, "sent", 1), (now, 7, "sent", None),
            (note, 8, "sent", None), (other, 9, "sent", 2)):
        database.record_send(alert, sub, "en", status, severity=severity)
    assert database.told("75212", old) == {1, 2, 6, 7}                         # 5 failed; 8 got the note; 9 is elsewhere
    assert database.told("75212", now) == {2, 6, 7}
    assert database.told("75212", old, 1) == {2, 6, 7}                         # 1 was only told of a chance
    assert database.told("75212", old, 2) == {2, 7}                            # 7: a row from before severities
    assert database.told("75212", old, 2, ("sent", "dry_run", "blocked_not_test_inbox")) == {2, 3, 4, 7}
    assert database.told("75212", note + 1) == database.told("75001", 0) == set()
    assert database.sent_to(now) == {2, 6, 7} and database.sent_to(note) == {8}
    assert database.sent_to(now, ("dry_run",)) == {3}


def test_init_adds_the_severity_to_a_table_made_by_an_older_version(database):
    database.record_send(1, 7, "en", "sent", "re_1")
    database._execute("ALTER TABLE sends DROP COLUMN severity")
    assert "severity" not in database._all("SELECT * FROM sends")[0]
    for _ in range(2):
        database.init()
        assert database._all("SELECT * FROM sends")[0]["severity"] is None
    assert database.record_send(2, 7, "en", "sent", "re_2", 1) is True


def test_alert_status_upsert_and_read_all(database):
    payload = {"zip": "75212", "label": "West Dallas", "status": "ok", "nowcast": 18.2, "aqi": 64,
               "category": "moderate", "prob_orange_3h": np.float64(0.07),
               "sensors": [{"sensor_index": 280474, "nowcast": 18.2, "prob": float("nan"), "fresh": True}],
               "active_alert": None}
    database.upsert_alert_status("75212", payload, "2026-12-21T04:07:31Z")
    database.upsert_alert_status("75216", {"zip": "75216", "status": "no_data", "nowcast": None},
                                 datetime(2026, 12, 21, 4, 8, 0, tzinfo=timezone.utc))
    got = database.alert_status_all()
    assert list(got) == ["75212", "75216"]
    assert got["75212"]["updated_at"] == "2026-12-21T04:07:31Z"
    assert got["75212"]["prob_orange_3h"] == pytest.approx(0.07)
    assert got["75212"]["sensors"][0]["prob"] is None and got["75212"]["active_alert"] is None
    assert got["75216"]["updated_at"] == "2026-12-21T04:08:00Z"
    database.upsert_alert_status("75212", {"zip": "75212", "status": "no_data"}, "2026-12-21T05:07:31Z")
    assert database.alert_status_all()["75212"] == {"zip": "75212", "status": "no_data",
                                                    "updated_at": "2026-12-21T05:07:31Z"}


# ── Subscriptions ────────────────────────────────────────────────────────────
def test_subscription_lifecycle(database):
    sub_id = database.add_subscription(_sub("h1"))
    assert isinstance(sub_id, int)
    assert database.add_subscription(_sub("h1", confirm_token="c2", unsubscribe_token="u2")) is None

    row = database.get_subscription_by_hash("h1")
    assert row["id"] == sub_id and row["email_enc"] == "enc-h1"
    assert row["zips"] == [{"zip": "75212", "label": "Home"}, {"zip": "75216", "label": None}]
    assert row["is_adult"] is True and row["confirmed"] is False and row["confirmed_at"] is None
    assert row["created_at"].endswith("Z") and row["updated_at"].endswith("Z")
    assert database.get_subscription_by_hash("nobody") is None
    assert database.confirmed_subscriptions() == []

    database.update_subscription(sub_id, {"level": "everyone", "zips": [{"zip": "75001", "label": "Work"}]})
    row = database.get_subscription_by_hash("h1")
    assert row["level"] == "everyone" and row["zips"] == [{"zip": "75001", "label": "Work"}]
    with pytest.raises(ValueError, match="unknown subscriptions columns"):
        database.update_subscription(sub_id, {"name": "Jo"})

    assert database.get_subscription_by_confirm_token("confirm-h1")["confirmed"] is False     # reading confirms nothing
    assert database.get_subscription_by_confirm_token("unknown") is None
    assert database.get_subscription_by_confirm_token("") is None
    confirmed = database.confirm_subscription("confirm-h1")
    assert confirmed["id"] == sub_id and confirmed["confirmed"] is True and confirmed["confirmed_at"]
    again = database.confirm_subscription("confirm-h1")
    assert again["confirmed"] is True and again["confirmed_at"] == confirmed["confirmed_at"]
    assert database.confirm_subscription("unknown") is None
    assert database.confirm_subscription("") is None
    subs = database.confirmed_subscriptions()
    assert [s["id"] for s in subs] == [sub_id] and subs[0]["zips"][0]["zip"] == "75001"
    assert subs[0]["confirmed"] is True

    database.record_send(10, sub_id, "both", "sent", "re_abc")
    database.record_send(10, 999, "en", "sent", "re_other")
    assert database.delete_subscription_by_token("unsub-h1") is True
    assert database.get_subscription_by_hash("h1") is None
    sends = {r["provider_id"]: r for r in database._all("SELECT * FROM sends")}
    assert len(sends) == 2                                    # counts kept...
    assert None in sends and sends[None]["subscription_id"] is None      # ...but no longer linked
    assert sends["re_other"]["subscription_id"] == 999
    assert database.delete_subscription_by_token("unsub-h1") is False
    assert database.delete_subscription_by_token("") is False


def test_add_subscription_rejects_unknown_columns(database):
    with pytest.raises(ValueError, match="unknown subscriptions columns"):
        database.add_subscription(_sub("h9", street="1 Main St"))


def test_prune_unconfirmed(database):
    old, recent = "2026-01-01T00:00:00Z", "2026-12-20T00:00:00Z"
    database.add_subscription(_sub("old", created_at=old, updated_at=old))
    database.add_subscription(_sub("old_confirmed", created_at=old, updated_at=old, confirmed=True))
    database.add_subscription(_sub("new", created_at=recent, updated_at=recent))
    # First entered long ago, but a sign-up yesterday sent a new confirm link: that link must work.
    database.add_subscription(_sub("resent", created_at=old, updated_at=recent))
    now = datetime(2026, 12, 21, tzinfo=timezone.utc)
    assert database.prune_unconfirmed(7, now=now) == 1
    assert database.get_subscription_by_hash("old") is None
    assert database.get_subscription_by_hash("old_confirmed") is not None
    assert database.get_subscription_by_hash("new") is not None
    assert database.get_subscription_by_hash("resent") is not None


def test_prune_unconfirmed_to_the_second(database):
    """A sign-up whose last confirmation email went out exactly 7 days before `now` is kept, one a
    second older is deleted, and a confirmed one is never deleted, however old."""
    now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
    week, week_and_a_second, long_ago = "2026-12-14T12:00:00Z", "2026-12-14T11:59:59Z", "2020-01-01T00:00:00Z"
    database.add_subscription(_sub("week", created_at=long_ago, updated_at=week))
    database.add_subscription(_sub("week_and_a_second", created_at=long_ago, updated_at=week_and_a_second))
    database.add_subscription(_sub("confirmed_edge", created_at=long_ago, updated_at=week_and_a_second,
                                   confirmed=True, confirmed_at=week_and_a_second))
    database.add_subscription(_sub("confirmed_old", created_at=long_ago, updated_at=long_ago, confirmed=True,
                                   confirmed_at=long_ago))

    assert database.prune_unconfirmed(7, now=now) == 1
    assert database.get_subscription_by_hash("week_and_a_second") is None
    assert database.get_subscription_by_hash("week") is not None
    # One second later the other one goes too; the confirmed ones stay, even ten years later.
    assert database.prune_unconfirmed(7, now=now + timedelta(seconds=1)) == 1
    assert database.get_subscription_by_hash("week") is None
    assert database.prune_unconfirmed(7, now=now + timedelta(days=3650)) == 0
    assert {r["email_hash"] for r in database._all("SELECT email_hash FROM subscriptions")} == {
        "confirmed_edge", "confirmed_old"}


def test_signup_attempts_count_and_expire(database):
    for at in (T0, T0 + 10, T0 + 20):
        database.add_signup_attempt("ipA", at)
    database.add_signup_attempt("ipB", T0 + 30)
    assert database.count_signup_attempts("ipA", T0) == 3
    assert database.count_signup_attempts("ipA", T0 + 15) == 1
    assert database.count_signup_attempts("nobody", 0) == 0
    database.add_signup_attempt("ipA", T0 + 4000)            # blanks the IP hash of every attempt over an hour old
    assert database.count_signup_attempts("ipA", 0) == 1
    assert database.count_signup_attempts("ipB", 0) == 0
    assert database.count_all_signup_attempts(0) == 5        # the times stay, for the daily limit
    hashes = [r["ip_hash"] for r in database._all("SELECT ip_hash FROM signup_attempts ORDER BY at")]
    assert hashes == [None, None, None, None, "ipA"]
    database.add_signup_attempt("ipC", T0 + 86400 + 31)      # deletes every attempt over a day old
    assert [r["at"] for r in database._all("SELECT at FROM signup_attempts ORDER BY at")] == [T0 + 4000,
                                                                                            T0 + 86400 + 31]


def test_count_all_signup_attempts_and_hourly_prune(database):
    for ip, at in (("ipA", T0), ("ipB", T0 + 10), ("ipC", T0 + 1800)):
        database.add_signup_attempt(ip, at)
    assert database.count_all_signup_attempts(T0) == 3
    assert database.count_all_signup_attempts(T0 + 11) == 1
    # The hourly job prunes even when nobody signs up: IP hashes over an hour old are blanked...
    assert database.prune_signup_attempts(now=T0 + 3600 + 15) == 2     # T0 and T0+10 are over an hour old
    assert database.count_all_signup_attempts(0) == 3
    assert database.count_signup_attempts("ipA", 0) == 0
    assert database.count_signup_attempts("ipC", 0) == 1
    assert database.prune_signup_attempts(now=T0 + 3600 + 15) == 0
    # ...and records over a day old are deleted (a row is counted once, deleted or blanked).
    assert database.prune_signup_attempts(now=T0 + 86400 + 15) == 3    # deletes T0 and T0+10, blanks ipC
    assert database.count_all_signup_attempts(0) == 1
    assert database.count_signup_attempts("ipC", 0) == 0
    assert database.prune_signup_attempts(now=T0 + 86400 + 1800 + 1) == 1   # deletes ipC's record
    assert database.count_all_signup_attempts(0) == 0
    assert database.prune_signup_attempts(now=T0 + 2 * 86400) == 0


@pytest.mark.parametrize("pruned_by", ["hourly job", "next sign-up"])
def test_signup_records_keep_their_hash_and_row_to_the_second(database, pruned_by):
    """At `now`, a sign-up record exactly SIGNUP_HASH_KEEP_S old keeps its IP hash and one a second
    older loses it; a record exactly SIGNUP_ROW_KEEP_S old is kept and one a second older is deleted.
    The same holds whether the hourly job prunes or the next accepted sign-up does. The API's limits
    count the sign-ups made at or after now - 3600 (per IP, and all IPs for the hour) and now - 86400
    (the day), so every record a limit counts still has its IP hash and its row."""
    now = T0 + 2 * 86400
    hour, day = dbm.SIGNUP_HASH_KEEP_S, dbm.SIGNUP_ROW_KEEP_S
    assert (hour, day) == (3600, 86400)
    made = {"an hour old": now - hour, "an hour and a second old": now - hour - 1,
            "a day old": now - day, "a day and a second old": now - day - 1}
    for ip_hash, at in made.items():
        database._execute("INSERT INTO signup_attempts (ip_hash, at) VALUES (?, ?)", (ip_hash, at))

    if pruned_by == "hourly job":
        assert database.prune_signup_attempts(now=now) == 3        # one deleted, two hashes blanked
    else:
        database.add_signup_attempt("the new one", now)

    left = {r["at"]: r["ip_hash"] for r in database._all("SELECT ip_hash, at FROM signup_attempts")}
    expected = {now - hour: "an hour old", now - hour - 1: None, now - day: None}
    if pruned_by == "next sign-up":
        expected[now] = "the new one"
    assert left == expected
    # The limits at `now`: the hour counts the record an hour old (and the new one), the day every
    # record left, the one a day old included.
    assert database.count_signup_attempts("an hour old", now - hour) == 1
    assert database.count_all_signup_attempts(now - hour) == (2 if pruned_by == "next sign-up" else 1)
    assert database.count_all_signup_attempts(now - day) == len(expected)


def test_the_wait_is_lifted_only_for_the_email_that_failed(database):
    noted = "2026-12-21T05:00:00Z"
    database.add_subscription(_sub("h1", updated_at=noted))
    database.add_subscription(_sub("h2", updated_at=noted, confirmed=True))
    earlier = datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc)
    times = lambda: [database.get_subscription_by_hash(h)["updated_at"] for h in ("h1", "h2")]
    assert database.lift_signup_wait("unsub-h1", "some-other-token", earlier) is False   # a newer link went out
    assert database.lift_signup_wait("unsub-h2", "confirm-h2", earlier) is False         # confirmed meanwhile
    assert database.lift_signup_wait("unsub-h1", None, earlier) is False                 # a notice, but not confirmed
    assert database.lift_signup_wait("", "confirm-h1", earlier) is False
    assert times() == [noted, noted]
    assert database.lift_signup_wait("unsub-h1", "confirm-h1", earlier) is True
    assert times() == ["2026-12-21T04:00:00Z", noted]
    assert database.lift_signup_wait("unsub-h2", None, earlier) is True                  # its notice failed
    assert times() == ["2026-12-21T04:00:00Z", "2026-12-21T04:00:00Z"]


def test_prune_forecasts_keeps_ninety_days(database):
    database.upsert_forecasts([
        {"time_utc": T0 - 91 * 86400, "sensor_index": 1, "nowcast": 5.0, "pm25": 5.0, "prob": 0.1,
         "model_version": "forecast_v1"},
        {"time_utc": T0 - 89 * 86400, "sensor_index": 1, "nowcast": 5.0, "pm25": 5.0, "prob": 0.1,
         "model_version": "forecast_v1"},
        {"time_utc": T0, "sensor_index": 1, "nowcast": 5.0, "pm25": 5.0, "prob": 0.1, "model_version": "forecast_v1"},
    ])
    assert database.prune_forecasts(90, now=T0) == 1
    assert [r["time_utc"] for r in database._all("SELECT time_utc FROM forecasts ORDER BY time_utc")] == \
        [T0 - 89 * 86400, T0]


def test_summary(database):
    a = database.add_subscription(_sub("a"))
    database.add_subscription(_sub("b"))
    database.confirm_subscription("confirm-a")
    database.insert_alert("75212", "orange", T0, "forecast", {})
    database.insert_alert("75212", "red", T0, "sensor_first", {})
    database.record_send(1, a, "en", "sent")
    database.record_send(2, a, "en", "dry_run")
    database.log_message({"zip": "75212", "passed": True, "used": "ai"})
    database.log_message({"zip": "75212", "passed": False, "used": "template"})
    s = database.summary()
    assert s["subscriptions"] == {"total": 2, "confirmed": 1, "unconfirmed": 1}
    assert s["alerts"] == {"total": 2, "by_level": {"orange": 1, "red": 1}}
    assert s["sends"] == {"total": 2, "by_status": {"sent": 1, "dry_run": 1}}
    assert s["messages"] == {"total": 2, "passed": 1, "by_used": {"ai": 1, "template": 1}}


def test_empty_summary(database):
    s = database.summary()
    assert s["subscriptions"]["total"] == 0 and s["alerts"]["total"] == 0 and s["messages"]["passed"] == 0


def test_sqlite_file_is_shared_between_connections(tmp_path):
    url = f"sqlite:///{tmp_path / 'shared.db'}"
    with dbm.connect(url) as one:
        one.init()
        one.insert_alert("75212", "orange", T0, "forecast", {})
    with dbm.connect(url) as two:
        assert two.last_alert("75212", ("orange",))["hour_utc"] == T0
    raw = sqlite3.connect(tmp_path / "shared.db")
    try:
        assert raw.execute("SELECT trigger FROM alerts").fetchone()[0] == "{}"     # JSON stored as TEXT
    finally:
        raw.close()


def test_no_nan_reaches_json_text(database):
    """NaN and infinity are not JSON: a browser's JSON.parse would reject the whole status."""
    database.upsert_alert_status("75212", {"v": [1.0, math.inf, -math.inf, float("nan")]}, "2026-12-21T00:00:00Z")
    raw = database._all("SELECT payload AS raw_text FROM alert_status")[0]["raw_text"]   # alias: not parsed
    assert isinstance(raw, str) and "NaN" not in raw and "Infinity" not in raw
    assert json.loads(raw) == {"v": [1.0, None, None, None]}
