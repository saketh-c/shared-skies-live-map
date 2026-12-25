"""Storage for Shared Skies Alerts: one small class over Postgres or SQLite.

    from alerts import db
    database = db.connect()          # DATABASE_URL, else the SQLite file alerts/data/alerts.db
    database.init()                  # creates the tables if missing (safe to repeat)
    ...
    database.close()

Engines:
* Postgres (`DATABASE_URL=postgresql://...` or `postgres://...`), through psycopg 3, imported only
  when used. The schema is alerts/sql/schema_postgres.sql. Connections run in autocommit mode with
  server-side prepared statements turned off, so Supabase's connection poolers work too.
* SQLite (`DATABASE_URL` unset, or `sqlite:///relative/path.db`, or `sqlite:////absolute/path.db`),
  through the standard library, in WAL mode with foreign keys off. The schema is SCHEMA_SQLITE below
  and has the same tables, columns and unique keys as the Postgres one.

Conventions, the same on both engines:
* Times that key rows (`time_utc`, `hour_utc`) are integer UNIX seconds at the start of a UTC hour;
  a misaligned value raises ValueError. `created_at`-style columns are ISO-8601 UTC text
  ("2026-12-21T04:07:31Z").
* JSON columns (subscriptions.zips, alerts.trigger, alert_messages.inputs and .reasons,
  alert_status.payload) are TEXT holding JSON. Writes take Python objects (a str is taken as JSON
  text already); reads return them parsed. NaN and infinity are stored as null.
* Booleans (is_adult, confirmed, passed) are 0/1 in SQLite and BOOLEAN in Postgres, and come back as
  Python bools.
* Rows come back as plain dicts.

The connection string is never printed: it holds the database password.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from . import config as C

SCHEMA_POSTGRES_PATH = Path(__file__).resolve().parent / "sql" / "schema_postgres.sql"

TABLES = ("subscriptions", "sensor_hourly", "sensor_fetch_tries", "forecasts", "alerts", "alert_messages",
          "sends", "alert_status", "signup_attempts")
ALERT_LEVELS = ("orange", "red", "purple", "improving", "test")
# A sign-up record's IP hash is blanked after an hour (the per-IP limit's window); the record itself,
# then only a time, is kept for a day for the service-wide daily limit.
SIGNUP_HASH_KEEP_S = 3600
SIGNUP_ROW_KEEP_S = 86400
SEND_STATUSES = ("dry_run", "sent", "blocked_not_test_inbox", "error")

SUBSCRIPTION_COLUMNS = ("email_enc", "email_hash", "zips", "language", "level", "is_adult", "confirmed",
                        "confirm_token", "unsubscribe_token", "created_at", "confirmed_at", "updated_at")
MESSAGE_COLUMNS = ("alert_id", "zip", "level", "kind", "model", "inputs", "raw_output", "passed",
                   "reasons", "used", "en", "es", "created_at")

_BOOL_COLUMNS = frozenset({"is_adult", "confirmed", "passed"})
_JSON_COLUMNS = frozenset({"zips", "trigger", "inputs", "reasons", "payload"})

SCHEMA_SQLITE = """
CREATE TABLE IF NOT EXISTS subscriptions (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    email_enc         TEXT NOT NULL,
    email_hash        TEXT NOT NULL UNIQUE,
    zips              TEXT NOT NULL,
    language          TEXT NOT NULL,
    level             TEXT NOT NULL,
    is_adult          INTEGER NOT NULL,
    confirmed         INTEGER NOT NULL DEFAULT 0,
    confirm_token     TEXT UNIQUE,
    unsubscribe_token TEXT NOT NULL UNIQUE,
    created_at        TEXT NOT NULL,
    confirmed_at      TEXT,
    updated_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sensor_hourly (
    sensor_index INTEGER NOT NULL,
    time_utc     INTEGER NOT NULL,
    pm25_cf_1_a  REAL,
    pm25_cf_1_b  REAL,
    humidity     REAL,
    fetched_at   TEXT NOT NULL,
    PRIMARY KEY (sensor_index, time_utc)
);
CREATE INDEX IF NOT EXISTS sensor_hourly_time_utc ON sensor_hourly (time_utc);

CREATE TABLE IF NOT EXISTS sensor_fetch_tries (
    sensor_index INTEGER PRIMARY KEY,
    last_try     INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS forecasts (
    time_utc      INTEGER NOT NULL,
    sensor_index  INTEGER NOT NULL,
    nowcast       REAL,
    pm25          REAL,
    prob          REAL,
    model_version TEXT,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (time_utc, sensor_index)
);

CREATE TABLE IF NOT EXISTS alerts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    zip        TEXT NOT NULL,
    level      TEXT NOT NULL,
    hour_utc   INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    trigger    TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (zip, level, hour_utc)
);
CREATE INDEX IF NOT EXISTS alerts_zip_hour_utc ON alerts (zip, hour_utc);

CREATE TABLE IF NOT EXISTS alert_messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_id   INTEGER,
    zip        TEXT,
    level      TEXT,
    kind       TEXT,
    model      TEXT,
    inputs     TEXT,
    raw_output TEXT,
    passed     INTEGER,
    reasons    TEXT,
    used       TEXT,
    en         TEXT,
    es         TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS alert_messages_alert_id ON alert_messages (alert_id);

CREATE TABLE IF NOT EXISTS sends (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_id        INTEGER NOT NULL,
    subscription_id INTEGER,
    language        TEXT NOT NULL,
    status          TEXT NOT NULL,
    provider_id     TEXT,
    severity        INTEGER,
    created_at      TEXT NOT NULL,
    UNIQUE (alert_id, subscription_id)
);
CREATE INDEX IF NOT EXISTS sends_subscription_id ON sends (subscription_id);

CREATE TABLE IF NOT EXISTS alert_status (
    zip        TEXT PRIMARY KEY,
    payload    TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS signup_attempts (
    ip_hash TEXT,
    at      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS signup_attempts_ip_hash_at ON signup_attempts (ip_hash, at);
CREATE INDEX IF NOT EXISTS signup_attempts_at ON signup_attempts (at);
"""


# ── Connecting ───────────────────────────────────────────────────────────────
def default_sqlite_path() -> Path:
    """The local database used when DATABASE_URL is unset (alerts/data/ is gitignored)."""
    return C.DATA / "alerts.db"


def connect(url: Optional[str] = None) -> "DB":
    """Open the database named by `url`, else by DATABASE_URL, else the default SQLite file."""
    url = (C.env("DATABASE_URL") if url is None else url).strip()
    if not url:
        return _connect_sqlite(str(default_sqlite_path()))
    scheme = url.split("://", 1)[0].lower() if "://" in url else ""
    if scheme in ("postgres", "postgresql"):
        return _connect_postgres(url)
    if scheme == "sqlite":
        return _connect_sqlite(_sqlite_path(url))
    # Never echo the value: it may hold a password.
    raise ValueError("DATABASE_URL must start with postgresql://, postgres:// or sqlite:///")


def _sqlite_path(url: str) -> str:
    """sqlite:///relative.db -> relative.db; sqlite:////abs/x.db -> /abs/x.db; sqlite:// -> memory."""
    rest = url.split("://", 1)[1]
    if rest == "":
        return ":memory:"
    if not rest.startswith("/"):
        raise ValueError("a SQLite DATABASE_URL looks like sqlite:///relative.db or sqlite:////absolute.db")
    return rest[1:] or ":memory:"


def _connect_sqlite(path: str) -> "DB":
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    # isolation_level=None: autocommit; multi-statement writes use explicit transactions.
    # check_same_thread=False: the API opens one connection per request, which a worker
    # thread may hand to another; it is never used by two threads at once.
    conn = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    if path != ":memory:":
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=OFF")
    ident = "sqlite:" + (path if path == ":memory:" else str(Path(path).resolve()))
    return DB("sqlite", conn, ident)


def _connect_postgres(url: str) -> "DB":
    import psycopg                      # lazy: SQLite-only runs never load the driver
    from psycopg.rows import dict_row
    conn = psycopg.connect(url, autocommit=True, row_factory=dict_row,
                           prepare_threshold=None, connect_timeout=10)
    ident = "postgres:" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    return DB("postgres", conn, ident)


# ── Value conversion ─────────────────────────────────────────────────────────
def now_iso() -> str:
    """The current time as ISO-8601 UTC text, to the second."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_text(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError("timestamps must be timezone-aware (UTC)")
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return str(value)


def _hour(value: Any, name: str = "time_utc") -> int:
    """Integer UNIX seconds at the start of a UTC hour, or ValueError."""
    t = int(value)
    if t != value or t % 3600:
        raise ValueError(f"{name} must be integer UNIX seconds at the start of a UTC hour, got {value!r}")
    return t


def _num(value: Any) -> Optional[float]:
    """A float, or None for missing, NaN and infinity."""
    if value is None:
        return None
    x = float(value)
    return x if math.isfinite(x) else None


def _plain(value: Any) -> Any:
    """A JSON-safe copy: numpy values become plain Python, NaN and infinity become None."""
    if hasattr(value, "tolist") and not isinstance(value, (str, bytes)):
        value = value.tolist()
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_plain(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _to_json(value: Any) -> Optional[str]:
    if value is None or isinstance(value, str):
        return value
    return json.dumps(_plain(value), ensure_ascii=False, allow_nan=False)


def _from_json(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return value


def _encode(column: str, value: Any) -> Any:
    if value is None:
        return None
    if column in _JSON_COLUMNS:
        return _to_json(value)
    if hasattr(value, "tolist") and not isinstance(value, (str, bytes)):
        value = value.tolist()                # a numpy scalar: neither driver can bind one
    if column in _BOOL_COLUMNS:
        return bool(value)
    return value


def _decode(row: Any) -> dict:
    out = dict(row)
    for key, value in out.items():
        if value is None:
            continue
        if key in _BOOL_COLUMNS:
            out[key] = bool(value)
        elif key in _JSON_COLUMNS:
            out[key] = _from_json(value)
    return out


def _known(row: dict, allowed: tuple[str, ...], table: str) -> dict:
    """The row restricted to `allowed` columns; an unknown key is a bug, so it raises."""
    extra = set(row) - set(allowed)
    if extra:
        raise ValueError(f"unknown {table} columns: {sorted(extra)}")
    return dict(row)


def _marks(n: int) -> str:
    return ", ".join("?" * n)


# ── The database ─────────────────────────────────────────────────────────────
class DB:
    """One open connection. SQL is written with `?` placeholders and adapted per engine."""

    def __init__(self, kind: str, conn: Any, ident: str):
        self.kind = kind            # "postgres" | "sqlite"
        self.ident = ident          # identifies the database without exposing a password
        self._conn = conn

    def __repr__(self) -> str:
        return f"<alerts.db.DB {self.kind}>"

    def __enter__(self) -> "DB":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._conn.close()

    # ── plumbing ─────────────────────────────────────────────────────────────
    def _sql(self, sql: str) -> str:
        if self.kind == "postgres":
            return sql.replace("%", "%%").replace("?", "%s")
        return sql

    def _execute(self, sql: str, params: Iterable[Any] = ()) -> Any:
        cur = self._conn.cursor()
        cur.execute(self._sql(sql), tuple(params))
        return cur

    def _executemany(self, sql: str, rows: list[tuple]) -> None:
        self._conn.cursor().executemany(self._sql(sql), rows)

    def _all(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        return [_decode(r) for r in self._execute(sql, params).fetchall()]

    def _one(self, sql: str, params: Iterable[Any] = ()) -> Optional[dict]:
        rows = self._all(sql, params)
        return rows[0] if rows else None

    def _insert_id(self, sql: str, params: Iterable[Any]) -> Optional[int]:
        """Run an INSERT (maybe with ON CONFLICT DO NOTHING); the new id, or None if nothing was inserted."""
        if self.kind == "postgres":
            row = self._execute(sql + " RETURNING id", params).fetchone()
            return None if row is None else int(row["id"])
        cur = self._execute(sql, params)
        return int(cur.lastrowid) if cur.rowcount == 1 else None

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        if self.kind == "postgres":
            with self._conn.transaction():
                yield
            return
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")

    # ── schema ───────────────────────────────────────────────────────────────
    def init(self) -> None:
        """Create the tables and indexes if they are missing. Safe to run again."""
        if self.kind == "postgres":
            # No parameters: psycopg sends the whole file in one simple query (one transaction).
            self._conn.execute(SCHEMA_POSTGRES_PATH.read_text(encoding="utf-8"))
        else:
            self._conn.executescript(SCHEMA_SQLITE)
            if not any(col[1] == "severity" for col in self._conn.execute("PRAGMA table_info(sends)")):
                self._conn.execute("ALTER TABLE sends ADD COLUMN severity INTEGER")   # a file made by an older version

    # ── hourly data ──────────────────────────────────────────────────────────
    def upsert_sensor_hourly(self, rows: list[dict]) -> int:
        """Insert or replace hourly readings (keys: sensor_index, time_utc, pm25_cf_1_a,
        pm25_cf_1_b, humidity, optional fetched_at). Returns the number of rows written."""
        now = now_iso()
        params = [(int(r["sensor_index"]), _hour(r["time_utc"]), _num(r.get("pm25_cf_1_a")),
                   _num(r.get("pm25_cf_1_b")), _num(r.get("humidity")), r.get("fetched_at") or now)
                  for r in rows]
        if not params:
            return 0
        with self._transaction():
            self._executemany(
                "INSERT INTO sensor_hourly (sensor_index, time_utc, pm25_cf_1_a, pm25_cf_1_b, humidity, fetched_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (sensor_index, time_utc) DO UPDATE SET pm25_cf_1_a = excluded.pm25_cf_1_a, "
                "pm25_cf_1_b = excluded.pm25_cf_1_b, humidity = excluded.humidity, fetched_at = excluded.fetched_at",
                params)
        return len(params)

    def sensor_hourly_since(self, t0: int) -> list[dict]:
        """Every stored reading with time_utc >= t0, by sensor then time."""
        return self._all("SELECT sensor_index, time_utc, pm25_cf_1_a, pm25_cf_1_b, humidity, fetched_at "
                         "FROM sensor_hourly WHERE time_utc >= ? ORDER BY sensor_index, time_utc", (int(t0),))

    def latest_sensor_hours(self) -> dict[int, int]:
        """sensor_index -> the latest time_utc stored for it."""
        rows = self._all("SELECT sensor_index, MAX(time_utc) AS latest FROM sensor_hourly GROUP BY sensor_index")
        return {int(r["sensor_index"]): int(r["latest"]) for r in rows}

    def sensor_fetch_tries(self) -> dict[int, int]:
        """sensor_index -> the number of its last fetch try, for every sensor the hourly fetch has
        tried. The hourly job numbers its tries in the order it makes them, across runs, so a
        lower number means a sensor tried longer ago."""
        rows = self._all("SELECT sensor_index, last_try FROM sensor_fetch_tries")
        return {int(r["sensor_index"]): int(r["last_try"]) for r in rows}

    def record_sensor_fetch_tries(self, tries: list[tuple[int, int]]) -> int:
        """Set the last try of each (sensor_index, last_try) pair, replacing the one stored.
        Returns the number of pairs written."""
        params = [(int(s), int(n)) for s, n in tries]
        if not params:
            return 0
        with self._transaction():
            self._executemany("INSERT INTO sensor_fetch_tries (sensor_index, last_try) VALUES (?, ?) "
                              "ON CONFLICT (sensor_index) DO UPDATE SET last_try = excluded.last_try", params)
        return len(params)

    def prune_sensor_hourly(self, keep_days: int = C.SENSOR_HOURLY_KEEP_DAYS, now: Optional[int] = None) -> int:
        """Delete readings older than `keep_days` before `now` (default: the current time).
        Returns the number of rows deleted."""
        now = int(time.time()) if now is None else int(now)
        cur = self._execute("DELETE FROM sensor_hourly WHERE time_utc < ?", (now - int(keep_days) * 86400,))
        return cur.rowcount

    def upsert_forecasts(self, rows: list[dict]) -> int:
        """Insert or replace forecasts (keys: time_utc, sensor_index, nowcast, pm25, prob,
        model_version, optional created_at). Returns the number of rows written."""
        now = now_iso()
        params = [(_hour(r["time_utc"]), int(r["sensor_index"]), _num(r.get("nowcast")), _num(r.get("pm25")),
                   _num(r.get("prob")), r.get("model_version"), r.get("created_at") or now)
                  for r in rows]
        if not params:
            return 0
        with self._transaction():
            self._executemany(
                "INSERT INTO forecasts (time_utc, sensor_index, nowcast, pm25, prob, model_version, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (time_utc, sensor_index) DO UPDATE SET nowcast = excluded.nowcast, "
                "pm25 = excluded.pm25, prob = excluded.prob, model_version = excluded.model_version, "
                "created_at = excluded.created_at",
                params)
        return len(params)

    # ── alerts ───────────────────────────────────────────────────────────────
    def insert_alert(self, zip: str, level: str, hour_utc: int, kind: str, trigger: dict) -> Optional[int]:
        """Record an alert; None if (zip, level, hour_utc) is already there, so a rerun of the
        same hour never alerts twice."""
        if level not in ALERT_LEVELS:
            raise ValueError(f"unknown alert level {level!r}")
        return self._insert_id(
            "INSERT INTO alerts (zip, level, hour_utc, kind, trigger, created_at) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (zip, level, hour_utc) DO NOTHING",
            (str(zip), level, _hour(hour_utc, "hour_utc"), kind, _to_json(trigger), now_iso()))

    def last_alert(self, zip: str, levels: tuple[str, ...]) -> Optional[dict]:
        """The most recent alert for the ZIP among `levels` (latest hour first), or None."""
        levels = (levels,) if isinstance(levels, str) else tuple(levels)
        if not levels:
            return None
        return self._one(f"SELECT * FROM alerts WHERE zip = ? AND level IN ({_marks(len(levels))}) "
                         "ORDER BY hour_utc DESC, id DESC LIMIT 1", (str(zip), *levels))

    def alerts_since(self, zip: str, t0: int) -> list[dict]:
        """The ZIP's alerts and notes with hour_utc >= t0, oldest first, without the samples of
        --force-test-alert."""
        return self._all("SELECT * FROM alerts WHERE zip = ? AND hour_utc >= ? AND level <> 'test' "
                         "ORDER BY hour_utc, id", (str(zip), int(t0)))

    def log_message(self, row: dict) -> int:
        """Log one message attempt (the columns of alert_messages; created_at defaults to now)."""
        values = {"created_at": now_iso(), **_known(row, MESSAGE_COLUMNS, "alert_messages")}
        cols = list(values)
        # A plain INSERT always inserts (or raises), so there is always an id.
        return int(self._insert_id(f"INSERT INTO alert_messages ({', '.join(cols)}) VALUES ({_marks(len(cols))})",
                                   [_encode(c, values[c]) for c in cols]))

    def record_send(self, alert_id: int, subscription_id: Optional[int], language: str, status: str,
                    provider_id: Optional[str] = None, severity: Optional[int] = None) -> bool:
        """Record an email of an alert to a subscriber. `severity` is how bad it said the air is
        (run_hourly.severity), None for the note that an alert is over. Each pair has one row, for the
        email that told them most: a new try replaces a row whose email did not go out, and an email
        that went out replaces one that said less. False if the row stays as it was. (A send with no
        subscriber, such as a demo to the test inbox, may pass None; those are never deduplicated.)"""
        if status not in SEND_STATUSES:
            raise ValueError(f"unknown send status {status!r}")
        cur = self._execute(
            "INSERT INTO sends (alert_id, subscription_id, language, status, provider_id, severity, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (alert_id, subscription_id) DO UPDATE SET "
            "language = excluded.language, status = excluded.status, provider_id = excluded.provider_id, "
            "severity = excluded.severity, created_at = excluded.created_at WHERE sends.status <> 'sent' "
            "OR (excluded.status = 'sent' AND excluded.severity > sends.severity)",
            (int(alert_id), None if subscription_id is None else int(subscription_id), language, status,
             provider_id, None if severity is None else int(severity), now_iso()))
        return cur.rowcount == 1

    def told(self, zip: str, first_alert_id: int, severity: int = 0, statuses: tuple[str, ...] = ("sent",)) -> set[int]:
        """The ids of the subscriptions that got an email which said the air of this ZIP is at least as
        bad as `severity`, for the alert `first_alert_id` or a later one. Notes that an alert is over
        do not count. `statuses`: the send statuses that count as an email. (A row from before
        December 24, 2026 has no severity: it counts for every one.)"""
        rows = self._all("SELECT DISTINCT s.subscription_id AS id FROM sends s JOIN alerts a ON a.id = s.alert_id "
                         "WHERE a.zip = ? AND a.id >= ? AND a.level <> 'improving' AND s.subscription_id IS NOT NULL "
                         f"AND s.status IN ({_marks(len(statuses))}) AND (s.severity IS NULL OR s.severity >= ?)",
                         (str(zip), int(first_alert_id), *statuses, int(severity)))
        return {int(r["id"]) for r in rows}

    def sent_to(self, alert_id: int, statuses: tuple[str, ...] = ("sent",)) -> set[int]:
        """The ids of the subscriptions that got the email of this one alert or note."""
        rows = self._all("SELECT subscription_id AS id FROM sends WHERE alert_id = ? AND subscription_id IS NOT NULL "
                         f"AND status IN ({_marks(len(statuses))})", (int(alert_id), *statuses))
        return {int(r["id"]) for r in rows}

    def upsert_alert_status(self, zip: str, payload: dict, updated_at: str) -> None:
        """Replace the ZIP's status (the JSON payload the Alerts tab reads)."""
        self._execute("INSERT INTO alert_status (zip, payload, updated_at) VALUES (?, ?, ?) "
                      "ON CONFLICT (zip) DO UPDATE SET payload = excluded.payload, updated_at = excluded.updated_at",
                      (str(zip), _to_json(payload), _iso_text(updated_at)))

    def alert_status_all(self) -> dict[str, dict]:
        """zip -> its status payload, with "updated_at" set from the row."""
        out = {}
        for r in self._all("SELECT zip, payload, updated_at FROM alert_status ORDER BY zip"):
            payload = dict(r["payload"]) if isinstance(r["payload"], dict) else {}
            payload["updated_at"] = r["updated_at"]
            out[r["zip"]] = payload
        return out

    def recent_messages(self, limit: int = 50) -> list[dict]:
        """The newest alert_messages rows first (they hold no subscriber data)."""
        return self._all("SELECT * FROM alert_messages ORDER BY id DESC LIMIT ?", (int(limit),))

    def summary(self) -> dict:
        """Counts for the admin summary. No subscriber data."""
        def grouped(sql: str) -> dict:
            return {r["k"]: int(r["n"]) for r in self._all(sql)}
        subs = grouped("SELECT confirmed AS k, COUNT(*) AS n FROM subscriptions GROUP BY confirmed")
        subs = {bool(k): n for k, n in subs.items()}
        alerts = grouped("SELECT level AS k, COUNT(*) AS n FROM alerts GROUP BY level")
        sends = grouped("SELECT status AS k, COUNT(*) AS n FROM sends GROUP BY status")
        used = grouped("SELECT used AS k, COUNT(*) AS n FROM alert_messages GROUP BY used")
        passed = grouped("SELECT passed AS k, COUNT(*) AS n FROM alert_messages GROUP BY passed")
        return {
            "subscriptions": {"total": sum(subs.values()), "confirmed": subs.get(True, 0),
                              "unconfirmed": subs.get(False, 0)},
            "alerts": {"total": sum(alerts.values()), "by_level": alerts},
            "sends": {"total": sum(sends.values()), "by_status": sends},
            "messages": {"total": sum(used.values()),
                         "passed": sum(n for k, n in passed.items() if k is not None and bool(k)),
                         "by_used": {(k or "none"): n for k, n in used.items()}},
        }

    # ── subscriptions ────────────────────────────────────────────────────────
    def add_subscription(self, row: dict) -> Optional[int]:
        """Insert a subscription (the columns of subscriptions; confirmed defaults to False and the
        timestamps to now). None if the email_hash is already there: the caller decides what to do."""
        now = now_iso()
        values = {"confirmed": False, "created_at": now, "updated_at": now,
                  **_known(row, SUBSCRIPTION_COLUMNS, "subscriptions")}
        cols = list(values)
        return self._insert_id(f"INSERT INTO subscriptions ({', '.join(cols)}) VALUES ({_marks(len(cols))}) "
                               "ON CONFLICT (email_hash) DO NOTHING",
                               [_encode(c, values[c]) for c in cols])

    def get_subscription_by_hash(self, email_hash: str) -> Optional[dict]:
        return self._one("SELECT * FROM subscriptions WHERE email_hash = ?", (email_hash,))

    def get_subscription_by_confirm_token(self, token: str) -> Optional[dict]:
        return self._one("SELECT * FROM subscriptions WHERE confirm_token = ?", (token,)) if token else None

    def subscription_exists(self, sub_id: int) -> bool:
        return self._one("SELECT id FROM subscriptions WHERE id = ?", (int(sub_id),)) is not None

    def update_subscription(self, sub_id: int, fields: dict) -> None:
        """Set some columns of one subscription; updated_at defaults to now."""
        values = {"updated_at": now_iso(), **_known(fields, SUBSCRIPTION_COLUMNS, "subscriptions")}
        sets = ", ".join(f"{c} = ?" for c in values)
        self._execute(f"UPDATE subscriptions SET {sets} WHERE id = ?",
                      [*(_encode(c, v) for c, v in values.items()), int(sub_id)])

    def confirm_subscription(self, token: str) -> Optional[dict]:
        """Confirm the subscription with this confirm token and return it, or None if no row has
        the token. Confirming twice is harmless: confirmed_at keeps the first time. The returned
        row also has newly_confirmed (not a column): True if this call confirmed it, False if it
        was confirmed already."""
        row = self.get_subscription_by_confirm_token(token)
        if row is None:
            return None
        row["newly_confirmed"] = not row["confirmed"]
        if row["newly_confirmed"]:
            now = now_iso()
            self._execute("UPDATE subscriptions SET confirmed = ?, confirmed_at = ?, updated_at = ? WHERE id = ?",
                          (True, now, now, row["id"]))
            row.update(confirmed=True, confirmed_at=now, updated_at=now)
        return row

    def delete_subscription_by_token(self, token: str) -> bool:
        """Delete the subscription with this unsubscribe token at once. Its send records are kept
        for the counts but no longer point to anyone (subscription and provider ids cleared).
        False if no row has the token."""
        if not token:
            return False
        with self._transaction():
            row = self._one("SELECT id FROM subscriptions WHERE unsubscribe_token = ?", (token,))
            if row is None:
                return False
            self._execute("DELETE FROM subscriptions WHERE id = ?", (row["id"],))
            self._execute("UPDATE sends SET subscription_id = NULL, provider_id = NULL WHERE subscription_id = ?",
                          (row["id"],))
        return True

    def prune_unconfirmed(self, older_than_days: int = 7, now: Optional[datetime] = None) -> int:
        """Delete sign-ups still unconfirmed `older_than_days` after their last confirmation email.
        An unconfirmed row's updated_at is that time: it is set when the row is made and again each
        time a sign-up with the same address sends a new confirm link (created_at is not, so it
        would delete a link sent yesterday for an address first entered a week ago). Returns the
        number deleted."""
        now = now or datetime.now(timezone.utc)
        cutoff = _iso_text(now - timedelta(days=int(older_than_days)))
        return self._execute("DELETE FROM subscriptions WHERE confirmed = ? AND updated_at < ?",
                             (False, cutoff)).rowcount

    def confirmed_subscriptions(self) -> list[dict]:
        """Every confirmed subscription, zips parsed to a list, oldest first."""
        return self._all("SELECT * FROM subscriptions WHERE confirmed = ? ORDER BY id", (True,))

    def count_signup_attempts(self, ip_hash: str, since: int) -> int:
        row = self._one("SELECT COUNT(*) AS n FROM signup_attempts WHERE ip_hash = ? AND at >= ?",
                        (ip_hash, int(since)))
        return int(row["n"]) if row else 0

    def count_all_signup_attempts(self, since: int) -> int:
        """Sign-ups from every IP since `since` (UNIX seconds), for the service-wide limits. Rows
        are kept for SIGNUP_ROW_KEEP_S, so `since` can be up to a day back."""
        row = self._one("SELECT COUNT(*) AS n FROM signup_attempts WHERE at >= ?", (int(since),))
        return int(row["n"]) if row else 0

    def prune_signup_attempts(self, now: Optional[int] = None, keep_hash_s: int = SIGNUP_HASH_KEEP_S,
                              keep_row_s: int = SIGNUP_ROW_KEEP_S) -> int:
        """Delete sign-up records older than `keep_row_s` (a day) before `now`, then blank the IP
        hash of those older than `keep_hash_s` (an hour). Returns the number of rows deleted or
        blanked. The hourly job calls this, so no IP hash outlives the per-IP limit's hour by more
        than about an hour, even when nobody signs up."""
        now = int(time.time()) if now is None else int(now)
        with self._transaction():
            deleted = self._execute("DELETE FROM signup_attempts WHERE at < ?", (now - int(keep_row_s),)).rowcount
            blanked = self._execute("UPDATE signup_attempts SET ip_hash = NULL WHERE ip_hash IS NOT NULL AND at < ?",
                                    (now - int(keep_hash_s),)).rowcount
        return int(deleted) + int(blanked)

    def lift_signup_wait(self, unsubscribe_token: str, confirm_token: Optional[str], updated_at: datetime) -> bool:
        """Set a subscription's updated_at back to `updated_at`. The API calls this when a sign-up
        email could not be sent, so that the wait counted from updated_at does not hold back the next
        try. For a confirmation email give its confirm token: the row changes only while it is
        unconfirmed and still has that token (no newer link went out). For the "already signed up"
        notice give None: the row changes only while it is confirmed. True if a row changed."""
        same, values = (("confirmed = ?", (True,)) if confirm_token is None else
                        ("confirmed = ? AND confirm_token = ?", (False, confirm_token)))
        return self._execute(f"UPDATE subscriptions SET updated_at = ? WHERE unsubscribe_token = ? AND {same}",
                             (_iso_text(updated_at), unsubscribe_token, *values)).rowcount > 0

    def prune_forecasts(self, keep_days: int = 90, now: Optional[int] = None) -> int:
        """Delete forecasts older than `keep_days` before `now`, so the table stays small on a free
        database tier. Returns the number deleted."""
        now = int(time.time()) if now is None else int(now)
        return self._execute("DELETE FROM forecasts WHERE time_utc < ?", (now - int(keep_days) * 86400,)).rowcount

    def add_signup_attempt(self, ip_hash: str, at: int) -> None:
        """Record a sign-up from this (hashed) IP at `at` (UNIX seconds). Also deletes the records
        older than a day and blanks the IP hash of those older than an hour, as
        prune_signup_attempts does."""
        with self._transaction():
            self._execute("DELETE FROM signup_attempts WHERE at < ?", (int(at) - SIGNUP_ROW_KEEP_S,))
            self._execute("UPDATE signup_attempts SET ip_hash = NULL WHERE ip_hash IS NOT NULL AND at < ?",
                          (int(at) - SIGNUP_HASH_KEEP_S,))
            self._execute("INSERT INTO signup_attempts (ip_hash, at) VALUES (?, ?)", (ip_hash, int(at)))
