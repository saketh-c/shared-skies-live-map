"""The web API (alerts/api.py) through FastAPI's TestClient.

Each test runs on a temporary SQLite file, and again on Postgres when TEST_DATABASE_URL is set (a
fresh schema per test, dropped afterwards, as in test_db.py). Dry run is on throughout (nothing is
ever sent), the keys are generated per test, and the replay folder is a temporary one. The API
takes a sign-up only when its email would really go out (api.signups_closed and
api.signups_open), never in dry run, so the `env` fixture opens sign-ups for the tests of
everything else; the tests of that rule put the real ones back.
GITHUB_ACTIONS is unset and the emails already printed are forgotten, so the dry-run printout is
the one Render shows (the masked address, every email), whether or not the tests run in GitHub
Actions, which sets GITHUB_ACTIONS=true for every step.
"""
import bisect
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import uuid

import pytest
from cryptography.fernet import Fernet
from fastapi import BackgroundTasks, FastAPI
from fastapi.testclient import TestClient

from alerts import api
from alerts import config as C
from alerts import crypto
from alerts import db as dbm
from alerts import email_render
from alerts import emailer

EMAIL = "Person.Test@Example.org"
IP = "203.0.113.5"
PG_URL = os.environ.get("TEST_DATABASE_URL", "").strip()


@pytest.fixture(params=["sqlite", "postgres"])
def database_url(request, tmp_path):
    """A fresh SQLite file, or (when TEST_DATABASE_URL is set) a fresh Postgres schema that is
    dropped afterwards."""
    if request.param == "sqlite":
        yield f"sqlite:///{tmp_path / 'alerts.db'}"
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
def env(monkeypatch, database_url):
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("EMAIL_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("EMAIL_HASH_PEPPER", "test-pepper-not-a-secret")
    monkeypatch.setenv("ALERTS_DRY_RUN", "true")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://site.example")
    monkeypatch.setenv("ALERTS_API_BASE_URL", "https://api.example")
    for name in ("ADMIN_TOKEN", "ALERTS_TEST_INBOX", "ALERTS_SEND_TO_SUBSCRIBERS", "RESEND_API_KEY",
                 "ALERTS_FROM_EMAIL", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(api, "signups_closed", lambda: False)          # see the module docstring
    monkeypatch.setattr(api, "signups_open", lambda email: True)
    api.clear_status_cache()
    emailer.forget_printed()
    yield monkeypatch
    api.clear_status_cache()
    emailer.forget_printed()


@pytest.fixture
def client(env):
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as c:
        yield c


@pytest.fixture
def sent(monkeypatch):
    """Every email the API hands to emailer.send, with the real (dry-run) result."""
    calls = []
    real_send = emailer.send

    def spy(to, subject, html, text, headers=None):
        result = real_send(to, subject, html, text, headers)
        calls.append({"to": to, "subject": subject, "html": html, "text": text, "headers": headers,
                      "result": result})
        return result

    monkeypatch.setattr(emailer, "send", spy)
    return calls


REAL_SIGNUPS_CLOSED, REAL_SIGNUPS_OPEN = api.signups_closed, api.signups_open


def signup(**over):
    body = {"email": EMAIL, "zips": [{"zip": "75212", "label": "Home"}, {"zip": "75216", "label": None}],
            "language": "both", "level": "sensitive", "is_adult": True, "website": ""}
    body.update(over)
    return body


def post(client, body, ip=IP):
    return client.post("/api/alerts/subscribe", json=body, headers={"X-Forwarded-For": ip})


def press_confirm(client, token: str):
    """What the page behind the confirmation email's link sends: a POST to its own address."""
    return client.post(f"/api/alerts/confirm?token={token}")


def rows(table="subscriptions"):
    with dbm.connect() as d:
        d.init()
        return d._all(f"SELECT * FROM {table} ORDER BY 1")


def iso_ago(seconds: float) -> str:
    """The time `seconds` ago as the database stores it ("2026-12-21T04:07:31Z")."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - seconds))


def set_last_email(seconds_ago: float) -> str:
    """Make every subscription look as if its last sign-up email (updated_at: a confirmation
    email, or for a confirmed row its confirmation or last notice) went out `seconds_ago` seconds
    ago; returns that stored time."""
    stamp = iso_ago(seconds_ago)
    with dbm.connect() as d:
        d._execute("UPDATE subscriptions SET updated_at = ?", (stamp,))
    return stamp


OK = {"ok": True, "status": "check_email"}
COOLDOWN = api.CONFIRM_RESEND_COOLDOWN_S                              # before an address's second sign-up email
LATER = api.LATER_RESEND_COOLDOWN_S                                   # before each one after that
T0 = 1_766_300_400                                                    # 2025-12-21T07:00:00Z
# A sign-up for a confirmed address that asks for other choices than signup() stores: other ZIP
# codes and labels, another language and another level.
OTHER_CHOICES = {"language": "es", "level": "everyone",
                 "zips": [{"zip": "75001", "label": "Work"}, {"zip": "75216", "label": "School"}]}


def kind(email: dict) -> str:
    """Which sign-up email a captured email is, by its subject: "confirmation" or "notice" (the
    "already signed up" notice a confirmed address gets)."""
    for name, key in (("notice", "notice_subject"), ("confirmation", "confirm_subject")):
        if any(words[key] in email["subject"] for words in email_render.WORDS.values()):
            return name
    return "unknown"


class SignupClock:
    """A fake clock for sign-ups. alerts.api reads it through its `time` module and db.py stores
    its times (db.now_iso), so the limits, the resend cooldown, the 7-day expiry and the stored
    times all follow it."""

    def __init__(self, start: float = T0):
        self.now = float(start)

    def time(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.now

    def iso(self) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now))

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(env):
    fake = SignupClock()
    env.setattr(api, "time", fake)
    env.setattr(dbm, "now_iso", fake.iso)
    return fake


# ── Subscribe ────────────────────────────────────────────────────────────────
def test_subscribe_stores_an_encrypted_unconfirmed_row_and_sends_the_confirmation(client, sent, capsys):
    r = post(client, signup())
    assert r.status_code == 200 and r.json() == OK

    [row] = rows()
    assert EMAIL.lower() not in row["email_enc"].lower()
    assert crypto.decrypt_email(row["email_enc"]) == EMAIL
    assert row["email_hash"] == crypto.email_hash(EMAIL)
    assert row["confirmed"] is False and row["confirmed_at"] is None and row["is_adult"] is True
    assert row["zips"] == [{"zip": "75212", "label": "Home"}, {"zip": "75216", "label": None}]
    assert row["language"] == "both" and row["level"] == "sensitive"
    assert len(row["confirm_token"]) == 43 and len(row["unsubscribe_token"]) == 43

    [email] = sent
    assert email["to"] == EMAIL and email["result"]["status"] == "dry_run"
    assert email["subject"] == "Confirm your air alerts / Confirme sus alertas del aire"
    assert f"https://api.example/api/alerts/confirm?token={row['confirm_token']}" in email["text"]
    # No visible unsubscribe link (nothing is on yet): mail programs find the address in the
    # List-Unsubscribe header, and it deletes only on a POST.
    assert row["unsubscribe_token"] not in email["text"] and row["unsubscribe_token"] not in email["html"]
    assert email["headers"]["List-Unsubscribe"] == (
        f"<https://api.example/api/alerts/unsubscribe/one-click?token={row['unsubscribe_token']}>")
    assert email["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"

    out = capsys.readouterr().out
    assert "P***@E***.org" in out
    assert EMAIL.lower() not in out.lower() and row["confirm_token"] not in out

    [attempt] = rows("signup_attempts")
    assert attempt["ip_hash"] == crypto.ip_hash(IP) and IP not in json.dumps(attempt)


def test_honeypot_gets_the_same_answer_and_nothing_happens(client, sent):
    r = post(client, signup(website="https://spam.example"))
    assert r.status_code == 200 and r.json() == OK
    assert rows() == [] and rows("signup_attempts") == [] and sent == []


@pytest.mark.parametrize("over, code", [
    ({"email": "not-an-email"}, "invalid_email"),
    ({"email": ""}, "invalid_email"),
    ({"email": None}, "invalid_email"),
    ({"email": 42}, "invalid_email"),
    ({"email": "a@b"}, "invalid_email"),
    ({"email": "a b@example.org"}, "invalid_email"),
    ({"email": "a@example.org\nBcc: x@y.org"}, "invalid_email"),
    ({"email": "x" * 243 + "@example.org"}, "invalid_email"),                  # 255 characters
    ({"zips": []}, "invalid_zips"),
    ({"zips": None}, "invalid_zips"),
    ({"zips": "75212"}, "invalid_zips"),
    ({"zips": [{"zip": z} for z in ("75212", "75216", "75001", "75006")]}, "invalid_zips"),
    ({"zips": [{"zip": "75212"}, {"zip": "75212", "label": "Work"}]}, "invalid_zips"),
    ({"zips": [{"zip": "10001"}]}, "invalid_zips"),
    ({"zips": [{"zip": "7521"}]}, "invalid_zips"),
    ({"zips": [{"zip": None}]}, "invalid_zips"),
    ({"zips": [{"zip": "75212", "label": "Gym"}]}, "invalid_zips"),
    ({"zips": [{"zip": "75212", "label": "home"}]}, "invalid_zips"),
    ({"language": "fr"}, "invalid_language"),
    ({"language": ["en"]}, "invalid_language"),
    ({"level": "all"}, "invalid_level"),
    ({"is_adult": False}, "must_be_adult"),
    ({"is_adult": "true"}, "must_be_adult"),
    ({"is_adult": 1}, "must_be_adult"),
    ({"is_adult": None}, "must_be_adult"),
    ({"email": "bad", "zips": [], "is_adult": False}, "invalid_email"),        # the first bad field wins
])
def test_validation_errors(client, sent, over, code):
    r = post(client, signup(**over))
    assert r.status_code == 400 and r.json() == {"detail": code}
    assert rows() == [] and sent == []


def test_missing_is_adult_is_refused(client):
    body = signup()
    del body["is_adult"]
    assert post(client, body).json() == {"detail": "must_be_adult"}


def test_not_a_json_object_is_an_invalid_request(client):
    # The last two nest deeper than Python's recursion limit while staying under MAX_BODY_BYTES.
    for content in (b"not json", b"[1, 2]", b"", b"\xff\xfe", b"[" * 15_000, b'{"a":' * 3_000):
        r = client.post("/api/alerts/subscribe", content=content, headers={"Content-Type": "application/json"})
        assert r.status_code == 400 and r.json() == {"detail": "invalid_request"}


def test_oversized_bodies_are_refused_unread(client, sent):
    pad = "x" * api.MAX_BODY_BYTES
    r = post(client, signup(pad=pad))                                    # Content-Length says too big
    assert r.status_code == 413 and r.json() == {"detail": "invalid_request"}

    def chunks():                                                        # chunked: no Content-Length
        yield json.dumps(signup())[:-1].encode() + b', "pad": "'
        for _ in range(64):
            yield b"x" * 1024
        yield b'"}'
    r = client.post("/api/alerts/subscribe", content=chunks(),
                    headers={"Content-Type": "application/json", "X-Forwarded-For": IP})
    assert r.status_code == 413 and r.json() == {"detail": "invalid_request"}
    assert rows() == [] and rows("signup_attempts") == [] and sent == []
    # A body just under the limit (unknown fields are ignored) is fine.
    assert post(client, signup(pad="x" * (api.MAX_BODY_BYTES - 1024))).json() == OK


def test_defaults_and_lenient_zip_forms(client, sent):
    body = signup(zips=["75212", {"zip": 75216, "label": ""}, {"zip": " 75001 ", "label": "Work"}])
    del body["language"], body["level"]
    assert post(client, body).json() == OK
    [row] = rows()
    assert row["language"] == "both" and row["level"] == "sensitive"
    assert row["zips"] == [{"zip": "75212", "label": None}, {"zip": "75216", "label": None},
                           {"zip": "75001", "label": "Work"}]


@pytest.mark.parametrize("missing", ["EMAIL_ENCRYPTION_KEY", "EMAIL_HASH_PEPPER"])
def test_not_configured(client, env, sent, missing):
    env.delenv(missing)
    r = post(client, signup())
    assert r.status_code == 503 and r.json() == {"detail": "not_configured"}
    assert rows() == [] and sent == []


def test_a_bad_encryption_key_is_not_configured(client, env, sent):
    post(client, signup())                                    # subscribed while the key was good
    [row] = rows()
    press_confirm(client, row['confirm_token'])
    attempts = rows("signup_attempts")
    env.setenv("EMAIL_ENCRYPTION_KEY", "not-a-fernet-key")
    # A new and an already subscribed address get the same answer, before anything is stored.
    for email in ("new.person@example.org", EMAIL):
        r = post(client, signup(email=email, level="everyone"))
        assert r.status_code == 503 and r.json() == {"detail": "not_configured"}
    assert rows() == [{**row, "confirmed": True, "confirmed_at": rows()[0]["confirmed_at"],
                       "updated_at": rows()[0]["updated_at"]}]
    assert rows("signup_attempts") == attempts and len(sent) == 1


def test_five_signups_per_ip_per_hour(client, sent):
    for i in range(5):
        assert post(client, signup(email=f"person{i}@example.org")).status_code == 200
    r = post(client, signup(email="person5@example.org"))
    assert r.status_code == 429 and r.json() == {"detail": "rate_limited"}
    assert len(rows()) == 5 and len(sent) == 5                       # the 6th stored and sent nothing
    # The first X-Forwarded-For hop is the client; another client is not limited.
    assert post(client, signup(email="p6@example.org"), ip=f"{IP}, 10.0.0.1").status_code == 429
    assert post(client, signup(email="p6@example.org"), ip="198.51.100.9, 10.0.0.1").status_code == 200
    # Without the header, the socket peer counts.
    assert client.post("/api/alerts/subscribe", json=signup(email="p7@example.org")).status_code == 200
    assert {r["ip_hash"] for r in rows("signup_attempts")} == {
        crypto.ip_hash(IP), crypto.ip_hash("198.51.100.9"), crypto.ip_hash("testclient")}


def test_invalid_requests_do_not_use_up_the_limit(client):
    for _ in range(8):
        post(client, signup(email="bad"))
    assert post(client, signup()).status_code == 200


# Limits for all IPs together: the per-IP limit trusts X-Forwarded-For, which a direct caller can
# forge, and Resend's 100 free emails a day are shared with the alert emails.
def confirmed_subscriber(client) -> dict:
    """EMAIL, signed up (one sign-up recorded) and confirmed."""
    post(client, signup(), ip="192.0.2.1")
    [row] = rows()
    assert press_confirm(client, row['confirm_token']).status_code == 200
    return rows()[0]


def assert_refused_alike(client, sent, unconfirmed_email):
    """A new address, an unconfirmed one and a confirmed one, each from an IP never seen before,
    get the very same 429, and nothing is recorded, stored or sent."""
    before = (rows(), rows("signup_attempts"), len(sent))
    answers = [post(client, signup(email="new.person@example.org"), ip="198.51.100.71"),
               post(client, signup(email=unconfirmed_email, level="everyone"), ip="198.51.100.73"),
               post(client, signup(level="everyone", zips=[{"zip": "75001", "label": "Work"}]), ip="198.51.100.72")]
    for r in answers:
        assert r.status_code == 429 and r.json() == {"detail": "rate_limited"}
        assert r.content == answers[0].content and dict(r.headers) == dict(answers[0].headers)
    assert (rows(), rows("signup_attempts"), len(sent)) == before


def test_thirty_signups_an_hour_from_all_ips_together(client, sent):
    confirmed_subscriber(client)                                      # sign-up 1 this hour
    now = int(time.time())
    with dbm.connect() as d:                                          # 28 more, each from its own IP
        for i in range(api.SIGNUPS_ALL_PER_HOUR - 2):
            d.add_signup_attempt(f"another-ip-{i}", now - 60)
    assert post(client, signup(email="number.thirty@example.org"), ip="198.51.100.70").json() == OK
    assert len(rows("signup_attempts")) == api.SIGNUPS_ALL_PER_HOUR == 30
    assert_refused_alike(client, sent, "number.thirty@example.org")
    with dbm.connect() as d:                                          # an hour later they no longer count
        d._execute("UPDATE signup_attempts SET at = ?", (now - 3600 - 60,))
    assert post(client, signup(email="new.person@example.org"), ip="198.51.100.71").json() == OK


def test_fifty_signups_in_24_hours_from_all_ips_together(client, sent, clock):
    """Fifty accepted sign-ups, each from its own IP and spread over more than two hours so the
    hourly limit never stops them, refuse the next one alike for a new, an unconfirmed and a
    confirmed address. A sign-up stops counting once it is more than 24 hours old."""
    first = clock.now
    confirmed_subscriber(client)                                      # sign-up 1 (EMAIL), confirmed
    for i in range(api.SIGNUPS_ALL_PER_DAY - 1):                      # sign-ups 2 to 50, 3 minutes apart
        clock.advance(180)
        assert post(client, signup(email=f"person{i}@example.org"), ip=f"198.51.100.{i + 1}").json() == OK
    assert api.SIGNUPS_ALL_PER_DAY == 50 and len(sent) == 50          # one confirmation email each
    with dbm.connect() as d:
        assert d.count_all_signup_attempts(int(clock.now) - api.DAY_S) == 50
        assert d.count_all_signup_attempts(int(clock.now) - api.HOUR_S) < api.SIGNUPS_ALL_PER_HOUR
    assert_refused_alike(client, sent, "person0@example.org")         # person0 is still unconfirmed
    clock.now = first + api.DAY_S                                     # sign-up 1 is 24 hours old: it counts
    assert_refused_alike(client, sent, "person0@example.org")
    clock.advance(1)                                                  # one second later it does not
    assert post(client, signup(email="new.person@example.org"), ip="198.51.100.80").json() == OK
    assert len(sent) == 51
    r = post(client, signup(email="another.person@example.org"), ip="198.51.100.81")
    assert r.status_code == 429 and r.json() == {"detail": "rate_limited"}   # sign-up 2 still counts
    assert len(sent) == 51


def test_the_hourly_limits_count_a_signup_until_it_is_more_than_an_hour_old(client, sent, clock):
    """The per-IP and the hourly limit at their edge: a sign-up exactly an hour old still counts,
    one a second older does not (as for the daily limit at 24 hours). A refused sign-up records
    and sends nothing."""
    def refused(email, ip):
        before = (rows("signup_attempts"), len(sent))
        r = post(client, signup(email=email), ip=ip)
        assert (r.status_code, r.json()) == (429, {"detail": "rate_limited"})
        assert (rows("signup_attempts"), len(sent)) == before

    start = clock.now                                                 # 5 from one IP at one time
    for i in range(C.SIGNUPS_PER_IP_PER_HOUR):
        assert post(client, signup(email=f"person{i}@example.org")).json() == OK
    clock.now = start + api.HOUR_S                                    # an hour later they still count
    refused("late@example.org", IP)
    clock.advance(1)                                                  # a second later they do not
    assert post(client, signup(email="late@example.org")).json() == OK

    clock.advance(2 * api.HOUR_S)                                     # 30 from 30 IPs at one time
    start = clock.now
    for i in range(api.SIGNUPS_ALL_PER_HOUR):
        assert post(client, signup(email=f"many{i}@example.org"), ip=f"198.51.100.{i + 1}").json() == OK
    clock.now = start + api.HOUR_S
    refused("later@example.org", "198.51.100.200")
    clock.advance(1)
    assert post(client, signup(email="later@example.org"), ip="198.51.100.200").json() == OK
    assert len(sent) == C.SIGNUPS_PER_IP_PER_HOUR + api.SIGNUPS_ALL_PER_HOUR + 2


def test_the_database_keeps_sign_up_records_as_long_as_the_limits_look_back():
    assert dbm.SIGNUP_HASH_KEEP_S >= api.HOUR_S       # the per-IP limit reads the last hour's IP hashes
    assert dbm.SIGNUP_ROW_KEEP_S >= api.DAY_S         # the daily limit reads the last 24 hours' sign-ups


def test_every_accepted_signup_gets_the_same_answer_and_counts_once_whatever_the_address(client, env, sent):
    """The answer (status, body and headers) is the same, the counts the limits read grow by
    exactly one, and the sign-up runs the same number of database statements (so its answer takes
    about as long), whether the address is new, unconfirmed (within its hour or after it) or
    confirmed (within its hour or after it), and whether or not an email goes out. Each sign-up
    sends at most one email: a confirmation email, or for a confirmed address the "already signed
    up" notice."""
    statements = [0]
    execute = dbm.DB._execute

    def counting(self, sql, params=()):
        statements[0] += 1
        return execute(self, sql, params)
    env.setattr(dbm.DB, "_execute", counting)

    def counts():
        now = int(time.time())
        with dbm.connect() as d:
            d.init()
            return (d.count_signup_attempts(crypto.ip_hash(IP), now - api.HOUR_S),
                    d.count_all_signup_attempts(now - api.HOUR_S), d.count_all_signup_attempts(now - api.DAY_S))
    answers, emails, work = [], [], []
    for case in ("new", "unconfirmed, within its hour", "unconfirmed, after its hour",
                 "confirmed, within its hour", "confirmed, after its hour"):
        if case.endswith("after its hour"):
            set_last_email(COOLDOWN + 60)
        if case == "confirmed, within its hour":             # confirmed just now: its hour starts
            assert press_confirm(client, rows()[0]['confirm_token']).status_code == 200
        before = counts()
        statements[0] = 0
        r = post(client, signup(**(OTHER_CHOICES if case.startswith("confirmed") else {})))
        work.append(statements[0])
        answers.append((r.status_code, r.content, sorted(r.headers.items())))
        assert counts() == tuple(n + 1 for n in before), case
        emails.append(len(sent))
    assert answers[0][0] == 200 and json.loads(answers[0][1]) == OK
    assert answers == [answers[0]] * 5                # the very same answer every time
    assert work == [work[0]] * 5 and work[0] > 0, work   # the same database work every time
    assert emails == [1, 1, 2, 2, 3]                  # a link for the new address and after the hour; a notice
    assert [kind(e) for e in sent] == ["confirmation", "confirmation", "notice"]


def oracle(client, victim: str):
    """An old probe: hold the daily count one below the limit, sign up the victim's address, then
    a canary address. When the daily limit counted unconfirmed sign-ups, a confirmed victim added
    nothing to it, so the canary got in only when the victim was already confirmed."""
    with dbm.connect() as d:
        d.init()
        d._execute("DELETE FROM subscriptions")
        d._execute("DELETE FROM signup_attempts")
    if victim != "new":                                               # the victim signed up two days ago
        post(client, signup(), ip="192.0.2.1")
        if victim == "confirmed":
            assert press_confirm(client, rows()[0]['confirm_token']).status_code == 200
        set_last_email(2 * 86400)
    now = int(time.time())
    with dbm.connect() as d:
        d._execute("DELETE FROM signup_attempts")                     # (two days ago: no longer counted)
        for i in range(api.SIGNUPS_ALL_PER_DAY - 1):                  # the prober's 49, 2 to 18 hours ago
            d.add_signup_attempt(f"prober-ip-{i}", now - 2 * 3600 - 1200 * i)
    probe = post(client, signup(), ip="198.51.100.1")
    canary = post(client, signup(email="canary@prober.example"), ip="198.51.100.2")
    return probe, canary


def test_the_old_oracle_cannot_tell_a_confirmed_address_from_a_new_one(client, sent):
    answers = {victim: oracle(client, victim) for victim in ("confirmed", "unconfirmed", "new")}
    for victim, (probe, canary) in answers.items():
        assert probe.status_code == 200 and probe.json() == OK, victim
        assert canary.status_code == 429 and canary.json() == {"detail": "rate_limited"}, victim

    def seen(r):
        return r.status_code, r.content, tuple(sorted(r.headers.items()))
    assert len({(seen(probe), seen(canary)) for probe, canary in answers.values()}) == 1


def most_in_24_hours(times: list[float]) -> int:
    """The most of these times inside any 24 hours, both ends included."""
    times = sorted(times)
    return max((bisect.bisect_right(times, t + api.DAY_S) - i for i, t in enumerate(times)), default=0)


def test_a_48_hour_flood_with_forged_ips_stays_within_the_email_limits(client, env, clock, capsys):
    """A flood over 48 hours on the fake clock, every request with a forged X-Forwarded-For never
    seen before: a burst of 40 new addresses, then every 20 minutes the same two inboxes again (one
    of them typed differently) and one new address. One inbox confirms after 12 hours, so its
    later sign-ups send "already signed up" notices. No 24 hours see more than 50 sign-up emails
    (confirmations and notices together), and no address gets two within an hour, or, after its second
    one, two within a day (counted anew once it is confirmed)."""
    emails = []                                       # (time, address, confirm token, or None for a notice)
    mismatched = []                                   # a notice with a confirm link, or a confirmation without

    def spy(to, subject, html, text, headers=None):   # never raises: send_signup_email would hide it
        link = re.search(r"/api/alerts/confirm\?token=([A-Za-z0-9_-]+)", text)
        emails.append((clock.now, crypto.normalize_email(to), link.group(1) if link else None))
        if (link is None) != (kind({"subject": subject}) == "notice"):
            mismatched.append(subject)
        return {"status": "dry_run", "id": None, "error": None}
    env.setattr(emailer, "send", spy)
    accepted, refused, forged = [], [], iter(range(1, 1 << 24))

    def attempt(email):
        n = next(forged)
        r = post(client, signup(email=email), ip=f"10.{n >> 16 & 255}.{n >> 8 & 255}.{n & 255}")
        if r.status_code == 200:
            accepted.append(clock.now)
        else:
            assert (r.status_code, r.json()) == (429, {"detail": "rate_limited"})
            refused.append(clock.now)

    for i in range(40):
        attempt(f"burst{i}@example.org")
    confirmed_at = None
    for step in range(48 * 3):
        clock.advance(20 * 60)
        attempt(f"victim{step % 2}@example.org")
        attempt(f"  VICTIM{(step + 1) % 2}@Example.ORG ")
        attempt(f"new{step}@example.org")
        if confirmed_at is None and clock.now - T0 >= 12 * 3600:     # victim0 confirms its newest link
            newest = [token for _, address, token in emails if address == "victim0@example.org" and token][-1]
            assert press_confirm(client, newest).status_code == 200
            confirmed_at = clock.now

    assert ": error" not in capsys.readouterr().out and mismatched == []   # every email reached the spy
    assert most_in_24_hours(accepted) == api.SIGNUPS_ALL_PER_DAY      # the flood reached the daily limit...
    assert most_in_24_hours([t for t, _, _ in emails]) <= api.SIGNUPS_ALL_PER_DAY   # ...and no 24 hours passed it
    assert len(emails) <= len(accepted) and len(refused) > len(accepted)
    for address in {a for _, a, _ in emails}:
        times = [t for t, a, _ in emails if a == address]
        spells = [times] if address != "victim0@example.org" else [
            [t for t in times if t <= confirmed_at], [t for t in times if t > confirmed_at]]
        for spell in spells:
            gaps = [later - earlier for earlier, later in zip(spell, spell[1:])]
            assert all(gap >= COOLDOWN for gap in gaps[:1]) and all(gap >= LATER for gap in gaps[1:]), (address, gaps)
            assert most_in_24_hours(spell) <= 3                     # the two ends of a day included
    # The two inboxes, signed up every 20 minutes, got a second link after an hour, and none
    # after confirming: from then on victim0 got notices, the first an hour or more after it
    # confirmed. Nobody else got a notice.
    for victim in ("victim0@example.org", "victim1@example.org"):
        assert len([1 for _, a, token in emails if a == victim and token]) >= 2
    assert not [t for t, a, token in emails if a == "victim0@example.org" and token and t >= confirmed_at]
    notices = [(t, a) for t, a, token in emails if token is None]
    assert notices and {a for _, a in notices} == {"victim0@example.org"}
    assert min(t for t, _ in notices) >= confirmed_at + api.CONFIRM_RESEND_COOLDOWN_S


# ── A confirmation email that failed ─────────────────────────────────────────
@pytest.mark.parametrize("status, retry_sends", [
    ("error", True), ("dry_run", False), ("blocked_not_test_inbox", False)])
def test_only_a_failed_confirmation_email_lets_an_immediate_retry_send_a_new_link(client, env, capsys, status,
                                                                                    retry_sends):
    texts = []

    def fake_send(to, subject, html, text, headers=None):
        texts.append(text)
        return {"status": status, "id": None, "error": "resend 500 application_error" if status == "error" else None}
    env.setattr(emailer, "send", fake_send)
    assert post(client, signup()).json() == OK
    [first] = rows()
    assert first["confirm_token"] in texts[0]
    cooling_down = api._resend_cooling_down(first["updated_at"], int(time.time()))
    assert cooling_down == (not retry_sends)                          # lifted only after an error
    r = post(client, signup(language="en"), ip="198.51.100.9")       # at once, from another IP
    assert r.status_code == 200 and r.json() == OK
    [row] = rows()
    assert row["language"] == "en"                                    # the choices are saved either way
    if retry_sends:
        assert len(texts) == 2 and row["confirm_token"] != first["confirm_token"]
        assert row["confirm_token"] in texts[1]                       # a new link, sent at once
    else:
        assert len(texts) == 1                                        # the hour still holds
        assert (row["confirm_token"], row["updated_at"]) == (first["confirm_token"], first["updated_at"])
    out = capsys.readouterr().out
    lifted = "confirmation email to P***@E***.org: error (resend 500 application_error); resend cooldown lifted"
    assert out.count(lifted) == (2 if status == "error" else 0)
    assert EMAIL.lower() not in out.lower() and "person.test" not in out.lower()


def test_a_confirmation_email_that_could_not_be_rendered_lets_a_retry_send_at_once(client, env, sent, capsys):
    real = email_render.confirmation_email
    failures = [RuntimeError("could not render")]

    def flaky(*args, **kwargs):
        if failures:
            raise failures.pop()
        return real(*args, **kwargs)
    env.setattr(email_render, "confirmation_email", flaky)
    assert post(client, signup()).json() == OK
    assert sent == []                                                 # nothing went out...
    out = capsys.readouterr().out
    assert "confirmation email to P***@E***.org: error (RuntimeError); resend cooldown lifted" in out
    assert post(client, signup(), ip="198.51.100.9").json() == OK     # ...so a retry sends a link at once
    [row] = rows()
    assert len(sent) == 1 and row["confirm_token"] in sent[0]["text"]


def test_lifting_the_cooldown_never_raises_and_touches_only_the_same_link(client, env, capsys):
    failed = {"status": "error", "id": None, "error": "network error: ConnectError"}
    env.setattr(emailer, "send", lambda *a, **k: failed)
    zips = [{"zip": "75212", "label": None}]
    assert post(client, signup()).json() == OK
    capsys.readouterr()
    # A link that is no longer the newest: the row is left alone.
    set_last_email(60)
    [before] = rows()
    result = api.send_signup_email(EMAIL, api.SignupEmail("confirmation", "en", zips, before["unsubscribe_token"],
                                                          "an-older-link-0123456789"))
    assert result["status"] == "error" and rows() == [before]
    assert "resend cooldown not lifted (the sign-up has changed since)" in capsys.readouterr().out
    # The database fails: logged by the error's type only, and nothing raises.
    def broken(self, *args, **kwargs):
        raise RuntimeError("database down at db.internal:5432 for person.test@example.org")
    env.setattr(dbm.DB, "lift_signup_wait", broken)
    assert post(client, signup(email="new.person@example.org"), ip="198.51.100.9").json() == OK
    out = capsys.readouterr().out
    assert ("confirmation email to n***@e***.org: error (network error: ConnectError); "
            "resend cooldown not lifted (RuntimeError)") in out
    assert "db.internal" not in out and "person.test" not in out.lower() and "new.person" not in out


# ── Sign-ups that arrive together ────────────────────────────────────────────
def run_together(n: int, target) -> list:
    """target(i) for i in 0..n-1, on n threads released at the same moment; their results."""
    barrier, results, errors = threading.Barrier(n), [None] * n, []

    def run(i):
        try:
            barrier.wait(timeout=30)
            results[i] = target(i)
        except BaseException as exc:                                  # reported below, not lost in a thread
            errors.append(exc)
    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    assert not errors and not any(t.is_alive() for t in threads), errors
    return results


def subscribe_directly(email: str, ip: str, **over) -> tuple[int, int]:
    """One sign-up through api._subscribe on the calling thread: (status code, emails queued)."""
    background = BackgroundTasks()
    response = api._subscribe(api.validate_signup(signup(email=email, **over)), ip, background)
    return response.status_code, len(background.tasks)


def test_signups_that_arrive_together_cannot_pass_a_limit_together(client, env):
    """Ten sign-ups at the same moment with three places left under the daily limit: three get in.
    The check is slowed down on purpose, so without api._signup_lock all ten would pass it before
    any of them was recorded."""
    assert post(client, signup(email="first@example.org")).json() == OK
    now = int(time.time())
    with dbm.connect() as d:
        for i in range(api.SIGNUPS_ALL_PER_DAY - 4):                  # 46 more earlier today: 47 in all
            d.add_signup_attempt(f"earlier-ip-{i}", now - 2 * 3600 - i)
    check = api._rate_limited

    def slow_check(database, ip_digest, now):
        refused = check(database, ip_digest, now)
        time.sleep(0.05)
        return refused
    env.setattr(api, "_rate_limited", slow_check)
    results = run_together(10, lambda i: subscribe_directly(f"together{i}@example.org", f"198.51.100.{i + 1}"))
    assert sorted(results) == [(200, 1)] * 3 + [(429, 0)] * 7
    assert len(rows("signup_attempts")) == api.SIGNUPS_ALL_PER_DAY


@pytest.mark.parametrize("state", ["unconfirmed", "confirmed"])
def test_signups_for_one_address_that_arrive_together_send_one_email(client, env, state):
    """Ten sign-ups for one address at the same moment, its hour over: one email (a new link, or
    for a confirmed address one "already signed up" notice), not ten. The lookup is slowed down on
    purpose, so without api._signup_lock all ten would find the hour over before any of them
    noted an email. A confirmed address keeps its choices."""
    assert post(client, signup()).json() == OK
    if state == "confirmed":
        assert press_confirm(client, rows()[0]['confirm_token']).status_code == 200
    set_last_email(COOLDOWN + 60)
    [before] = rows()
    lookup = dbm.DB.get_subscription_by_hash

    def slow_lookup(self, email_hash):
        row = lookup(self, email_hash)
        time.sleep(0.05)
        return row
    env.setattr(dbm.DB, "get_subscription_by_hash", slow_lookup)
    results = run_together(10, lambda i: subscribe_directly(EMAIL, f"198.51.100.{i + 1}", level="everyone"))
    assert sorted(results) == [(200, 0)] * 9 + [(200, 1)]
    [row] = rows()
    assert len(rows("signup_attempts")) == 11 and row["updated_at"] > before["updated_at"]
    if state == "unconfirmed":
        assert row["level"] == "everyone"
    else:
        assert {**row, "updated_at": before["updated_at"]} == before


def test_a_signup_over_a_limit_is_refused_without_waiting_for_the_lock(client, env):
    """In a flood, refused sign-ups must not queue behind the lock: the threads they would hold
    while waiting serve the rest of the backend too."""
    assert post(client, signup(email="first@example.org")).json() == OK
    now = int(time.time())
    with dbm.connect() as d:
        for i in range(api.SIGNUPS_ALL_PER_DAY - 1):                  # 50 in all: the daily limit is reached
            d.add_signup_attempt(f"earlier-ip-{i}", now - 2 * 3600 - i)
    results = []
    with api._signup_lock:                                            # held, as by a slow sign-up
        worker = threading.Thread(target=lambda: results.append(subscribe_directly("late@example.org", "198.51.100.9")))
        worker.start()
        worker.join(timeout=10)
        answered_while_held = not worker.is_alive()
    worker.join(timeout=30)
    assert answered_while_held and results == [(429, 0)]


def test_lifting_a_cooldown_waits_for_a_signup_of_the_same_address_in_progress(client, env):
    """A repeat sign-up within the hour writes back the time of the last confirmation email. A
    failed email's cooldown lifted between that sign-up's read and its write would be put back by
    the write, and the next sign-up would wait an hour for a link. _lift_resend_cooldown takes
    api._signup_lock, so it waits for the sign-up, and the cooldown ends up lifted."""
    env.setattr(emailer, "send", lambda *a, **k: {"status": "dry_run", "id": None, "error": None})
    assert post(client, signup()).json() == OK                        # a link just went out: in its hour
    [first] = rows()
    writing, lifted = threading.Event(), threading.Event()
    real_update, real_lift = dbm.DB.update_subscription, dbm.DB.lift_signup_wait

    def slow_update(self, sub_id, fields):                           # the repeat sign-up's write
        writing.set()
        lifted.wait(timeout=0.5)                                      # a lift that took no lock goes first
        return real_update(self, sub_id, fields)

    def lift(self, *args):
        try:
            return real_lift(self, *args)
        finally:
            lifted.set()
    env.setattr(dbm.DB, "update_subscription", slow_update)
    env.setattr(dbm.DB, "lift_signup_wait", lift)

    def step(i):
        if i == 0:
            return subscribe_directly(EMAIL, "198.51.100.9")
        assert writing.wait(timeout=30)
        return api._lift_resend_cooldown(api.SignupEmail("confirmation", "both", [], first["unsubscribe_token"],
                                                         first["confirm_token"]))
    assert run_together(2, step) == [(200, 0), "resend cooldown lifted"]
    [row] = rows()
    assert row["confirm_token"] == first["confirm_token"]
    assert not api._resend_cooling_down(row["updated_at"], int(time.time()))   # the next sign-up sends a link


def test_a_confirm_waits_for_a_signup_of_the_same_address_in_progress(client, env):
    """A sign-up for an unconfirmed address looks the row up, then writes its choices. A click on
    the confirm link between the two would confirm the row (the thank-you page showing the old
    choices) and then have the sign-up's choices written over the confirmed subscription.
    POST /confirm takes api._signup_lock, so it waits for the sign-up. Here the sign-up's hour was
    over, so it sent a new link, and the old one then finds nothing to confirm: no confirmed
    subscription ever holds the sign-up's choices unless they were confirmed through the new link."""
    assert post(client, signup()).json() == OK
    set_last_email(COOLDOWN + 60)
    [first] = rows()
    looked_up = threading.Event()
    lookup = dbm.DB.get_subscription_by_hash

    def slow_lookup(self, email_hash):                               # the sign-up's look-up, then a pause
        row = lookup(self, email_hash)
        looked_up.set()
        time.sleep(0.3)                                               # a confirm that took no lock lands here
        return row
    env.setattr(dbm.DB, "get_subscription_by_hash", slow_lookup)

    def step(i):
        if i == 0:
            return subscribe_directly(EMAIL, "198.51.100.9", **OTHER_CHOICES)
        assert looked_up.wait(timeout=30)
        return api.confirm(token=first["confirm_token"]).status_code
    assert run_together(2, step) == [(200, 1), 404]                  # a new link queued; the old one too late
    [row] = rows()
    assert row["confirmed"] is False and row["confirm_token"] != first["confirm_token"]
    assert (row["zips"], row["language"], row["level"]) == (OTHER_CHOICES["zips"], "es", "everyone")


def test_subscribing_again_before_confirming_an_hour_later_sends_a_new_link(client, sent):
    post(client, signup())
    set_last_email(COOLDOWN + 60)                                     # the first email went out 61 minutes ago
    [first] = rows()
    r = post(client, signup(email="  person.test@EXAMPLE.org ", language="en", level="everyone",
                            zips=[{"zip": "75001", "label": "Work"}]))
    assert r.status_code == 200 and r.json() == OK
    [row] = rows()                                                    # no new row
    assert row["id"] == first["id"] and row["confirmed"] is False
    assert (row["language"], row["level"]) == ("en", "everyone")
    assert row["zips"] == [{"zip": "75001", "label": "Work"}]
    assert row["confirm_token"] != first["confirm_token"]             # a new confirm link...
    assert row["unsubscribe_token"] == first["unsubscribe_token"]
    assert row["updated_at"] > first["updated_at"]                    # ...sent now: the next hour starts
    assert len(sent) == 2 and sent[1]["subject"] == "Confirm your air alerts"
    assert row["confirm_token"] in sent[1]["text"]
    assert press_confirm(client, first['confirm_token']).status_code == 404   # ...old one dead
    assert press_confirm(client, row['confirm_token']).status_code == 200


def test_subscribing_again_within_the_hour_saves_the_choices_and_sends_nothing(client, sent):
    """At most one confirmation email per address per hour. A repeat sooner than that saves the
    new choices, keeps the link already sent (and the time it went out), and sends no email; the
    answer is the same as ever."""
    post(client, signup())
    sent_at = set_last_email(COOLDOWN - 60)                           # the email went out 59 minutes ago
    [first] = rows()
    r = post(client, signup(email="  person.test@EXAMPLE.org ", language="en", level="everyone",
                            zips=[{"zip": "75001", "label": "Work"}]))
    assert r.status_code == 200 and r.json() == OK
    [row] = rows()
    assert (row["language"], row["level"]) == ("en", "everyone")
    assert row["zips"] == [{"zip": "75001", "label": "Work"}]
    choices = ("zips", "language", "level")
    assert ({k: v for k, v in row.items() if k not in choices}
            == {k: v for k, v in first.items() if k not in choices})  # nothing else changed...
    assert row["confirm_token"] == first["confirm_token"] and row["updated_at"] == sent_at
    assert len(sent) == 1                                             # ...and no second email
    assert press_confirm(client, first['confirm_token']).status_code == 200


def test_the_resend_cooldown_is_one_hour_and_after_the_second_email_a_day():
    now = 1_766_300_400                                               # 2025-12-21T07:00:00Z
    def stamp(t):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    assert (COOLDOWN, LATER) == (3600, 86400)
    assert api._resend_cooling_down(stamp(now), now) is True
    assert api._resend_cooling_down(stamp(now - 3599), now) is True
    assert api._resend_cooling_down(stamp(now - 3600), now) is False
    assert api._resend_cooling_down("2025-12-21T06:30:00+00:00", now) is True
    assert api._resend_cooling_down("2025-12-21T06:30:00", now) is True           # no zone: UTC
    # A time that cannot be read counts as long ago, so a new link can always go out.
    for unreadable in (None, "", "yesterday", 1_766_300_000):
        assert api._resend_cooling_down(unreadable, now) is False
    # `since`: when the row was made, or confirmed. The last email came with it: an hour. Later than
    # that: a second email went out, so a day.
    began = now - 5 * 86400
    for last, since, held in ((now - 3600, now - 3600, False), (now - 3599, now - 3600, True),
                              (now - 3600, now - 7200, True), (now - 86399, began, True), (now - 86400, began, False),
                              (now - 3600, None, False), (now - 86400, now - 60, False)):   # (lifted: before it began)
        assert api._resend_cooling_down(stamp(last), now, since=since and stamp(since)) is held, (last, since)


def test_unconfirmed_signups_expire(client):
    old = "2020-01-01T00:00:00Z"
    with dbm.connect() as d:
        d.init()
        d.add_subscription({"email_enc": "x", "email_hash": "old", "zips": [], "language": "en",
                            "level": "sensitive", "is_adult": True, "confirm_token": "c" * 43,
                            "unsubscribe_token": "u" * 43, "created_at": old, "updated_at": old})
    post(client, signup())
    assert [r["email_hash"] for r in rows()] == [crypto.email_hash(EMAIL)]


def test_a_resent_confirmation_link_outlives_the_first_signup(client, sent):
    post(client, signup())
    set_last_email(COOLDOWN + 60)
    post(client, signup())                           # a new confirm link (sent[1]) today...
    [row] = rows()
    with dbm.connect() as d:                         # ...for an address first entered long ago
        d._execute("UPDATE subscriptions SET created_at = ?", ("2020-01-01T00:00:00Z",))
    post(client, signup(email="someone.else@example.org"))     # the next sign-up prunes old rows
    assert row["id"] in [r["id"] for r in rows()]
    assert row["confirm_token"] in sent[1]["text"]
    assert press_confirm(client, row['confirm_token']).status_code == 200


# ── A sign-up for a confirmed address ────────────────────────────────────────
# Anyone can type a subscriber's address into the form. Such a sign-up must not change the
# subscription (for example to level "everyone", so orange alerts stop, or to other ZIP codes): it
# stores nothing, and the address gets an "already signed up" notice instead, the first at the earliest
# an hour after it was confirmed, then at most one a day.
def test_a_signup_never_changes_a_confirmed_subscription(client, sent, clock, capsys):
    """A sign-up with a subscriber's address that asks for other ZIP codes, labels, language and
    level gets the usual answer and changes nothing stored: the whole row is the same, but for
    updated_at, which becomes the time of the notice sent instead. The hourly job still reads the
    original choices. Within a day of the notice, a sign-up changes nothing at all."""
    before = confirmed_subscriber(client)
    clock.advance(COOLDOWN)                                           # an hour after confirming
    r = post(client, signup(**OTHER_CHOICES), ip="198.51.100.9")
    assert r.status_code == 200 and r.json() == OK
    [after] = rows()
    assert after == {**before, "updated_at": clock.iso()} and after["updated_at"] != before["updated_at"]
    with dbm.connect() as d:
        [read] = d.confirmed_subscriptions()                          # what the hourly job reads
    assert (read["zips"], read["language"], read["level"], read["is_adult"]) == (
        [{"zip": "75212", "label": "Home"}, {"zip": "75216", "label": None}], "both", "sensitive", True)
    assert (read["confirm_token"], read["unsubscribe_token"]) == (before["confirm_token"],
                                                                  before["unsubscribe_token"])
    assert [kind(e) for e in sent] == ["confirmation", "notice"] and sent[1]["to"] == EMAIL
    out = capsys.readouterr().out                                    # dry run: the masked address only
    assert "P***@E***.org" in out and EMAIL.lower() not in out.lower()
    clock.advance(LATER - 1)                                          # within a day of the notice
    for email in (EMAIL, "  person.test@EXAMPLE.org "):
        assert post(client, signup(email=email, **OTHER_CHOICES), ip="198.51.100.10").json() == OK
    assert rows() == [after] and len(sent) == 2


def test_a_confirmed_address_gets_at_most_one_notice_a_day(client, sent, clock):
    """Two or more sign-ups within a day: one notice. The next sign-up after the day: a second."""
    confirmed_subscriber(client)
    clock.advance(COOLDOWN + 60)
    first = clock.now
    for i, offset in enumerate((0, 60, 20 * 60, COOLDOWN, LATER - 1)):     # five sign-ups within a day
        clock.now = first + offset
        assert post(client, signup(**OTHER_CHOICES), ip=f"198.51.100.{i + 1}").json() == OK
    assert [kind(e) for e in sent] == ["confirmation", "notice"]
    clock.now = first + LATER                                         # the day is over
    assert post(client, signup(**OTHER_CHOICES), ip="198.51.100.9").json() == OK
    assert [kind(e) for e in sent] == ["confirmation", "notice", "notice"]
    assert rows()[0]["updated_at"] == clock.iso()                     # the next day counts from here


@pytest.mark.parametrize("state", ["unconfirmed", "confirmed"])
def test_the_wait_between_signup_emails_ends_at_the_same_edge_for_both_kinds(client, sent, clock, state):
    """One rule for both kinds of sign-up email: a sign-up a second before the wait is over sends
    nothing; one exactly at its end sends the next email (a new link for an unconfirmed address, a
    notice for a confirmed one), and the next wait counts from there. The first wait is an hour, so
    that someone who lost the email can ask again; each later one is a day, so that nobody can fill
    another person's inbox. For a confirmed address the first counts from the moment it was confirmed."""
    assert post(client, signup()).json() == OK                        # the confirmation email
    if state == "confirmed":
        clock.advance(600)
        assert press_confirm(client, rows()[0]['confirm_token']).status_code == 200
    expected = {"unconfirmed": "confirmation", "confirmed": "notice"}[state]
    last, ips = clock.now, iter(f"198.51.100.{i}" for i in range(1, 10))
    for emails, wait in ((2, COOLDOWN), (3, LATER), (4, LATER)):
        clock.now = last + wait - 1
        assert post(client, signup(), ip=next(ips)).json() == OK
        assert len(sent) == emails - 1                                # a second too soon: nothing
        clock.now = last + wait
        assert post(client, signup(), ip=next(ips)).json() == OK
        assert len(sent) == emails and kind(sent[-1]) == expected     # exactly then: the next email
        assert rows()[0]["updated_at"] == clock.iso()
        last = clock.now


@pytest.mark.parametrize("stored, asked", [("en", "es"), ("es", "both"), ("both", "en")])
def test_the_notice_shows_the_stored_choices_in_the_stored_language(client, sent, clock, stored, asked):
    """The notice shows the subscription as stored, in its stored language: its ZIP codes and
    labels, and the List-Unsubscribe headers of its own unsubscribe token. Nothing the new
    sign-up asked for appears."""
    post(client, signup(language=stored))
    [row] = rows()
    assert press_confirm(client, row['confirm_token']).status_code == 200
    clock.advance(COOLDOWN)
    assert post(client, signup(**{**OTHER_CHOICES, "language": asked}), ip="198.51.100.9").json() == OK
    notice = sent[-1]
    assert kind(notice) == "notice" and notice["to"] == EMAIL
    one_click_url = f"https://api.example/api/alerts/unsubscribe/one-click?token={row['unsubscribe_token']}"
    *email, headers = email_render.already_signed_up_email(stored, row["zips"], one_click_url)
    assert [notice["subject"], notice["html"], notice["text"]] == email
    assert {**notice["headers"], "X-Entity-Ref-ID": ""} == {**headers, "X-Entity-Ref-ID": ""}     # new in every email
    for lang in ("en", "es"):                                         # the stored language, not the asked one
        intro = email_render.WORDS[lang]["notice_intro"]
        assert (intro in notice["text"]) == (lang in email_render.languages(stored)), lang
    for asked_for in ("75001", "Work", "Trabajo", "School", "Escuela"):
        assert asked_for not in notice["text"] and asked_for not in notice["html"], asked_for
    assert ("- ZIP 75212 (Home)\n- ZIP 75216\n" in notice["text"]
            or "- Código postal 75212 (Casa)\n- Código postal 75216\n" in notice["text"])


def test_the_notice_escapes_the_stored_values(client, sent, clock):
    """Labels are checked at sign-up, but the notice shows whatever is stored, so it escapes it."""
    confirmed_subscriber(client)
    stored = [{"zip": "75212", "label": '<b onclick="x">Home & "Co"</b>'}]
    with dbm.connect() as d:
        d._execute("UPDATE subscriptions SET zips = ?", (json.dumps(stored),))
    clock.advance(COOLDOWN)
    assert post(client, signup(), ip="198.51.100.9").json() == OK
    notice = sent[-1]
    assert kind(notice) == "notice"
    assert "<b onclick" not in notice["html"] and 'onclick="x"' not in notice["html"]
    assert notice["html"].count("75212 (&lt;b onclick=&quot;x&quot;&gt;Home &amp; &quot;Co&quot;&lt;/b&gt;)") == 2
    assert notice["text"].count('75212 (<b onclick="x">Home & "Co"</b>)') == 2     # plain text stays plain


def test_opening_the_links_of_the_notice_deletes_nothing_and_a_post_unsubscribes(client, sent, clock):
    """The notice links to the subscription's unsubscribe page and the sign-up form, never to a confirm
    link. The List-Unsubscribe headers have the same address: a mail program's one-click POST to it
    deletes the subscription, while a GET (a person opening the page, or anti-spam software that opens
    every link in an email) deletes nothing."""
    before = confirmed_subscriber(client)
    clock.advance(COOLDOWN)
    assert post(client, signup(), ip="198.51.100.9").json() == OK
    notice = sent[-1]
    assert kind(notice) == "notice"
    page = f"https://api.example/api/alerts/unsubscribe/one-click?token={before['unsubscribe_token']}"
    assert notice["headers"].pop("X-Entity-Ref-ID")
    assert notice["headers"] == {"List-Unsubscribe": f"<{page}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}
    for body in (notice["html"], notice["text"]):
        assert before["confirm_token"] not in body and "/confirm" not in body
    tab = "https://site.example/?tab=alerts&amp;zip=75212"
    assert re.findall(r'href="([^"]*)"', notice["html"]) == [page, tab, page, tab + "&amp;lang=es"]
    link = page.replace("https://api.example", "")
    assert client.get(link).status_code == 200 and len(rows()) == 1
    r = client.post(link, content="List-Unsubscribe=One-Click",
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200 and "You are unsubscribed" in r.text and rows() == []


@pytest.mark.parametrize("spellings", [
    ["vic.tim@gmail.com", "victim+1@gmail.com", "v.i.c.t.i.m@googlemail.com", "Victim+news@Gmail.com"],
    ["person@example.org", "person+1@example.org", "PERSON+two@example.org"],
])
def test_one_inbox_cannot_be_filled_under_many_spellings(client, sent, spellings):
    """At Gmail dots and a +tag, elsewhere a +tag, make other addresses for one inbox. They count as one
    address: one row and one email, sent to the address as first typed."""
    for i, email in enumerate(spellings):
        assert post(client, signup(email=email), ip=f"198.51.100.{i + 1}").json() == OK
    assert len(rows()) == 1 and [e["to"] for e in sent] == spellings[:1]
    assert crypto.decrypt_email(rows()[0]["email_enc"]) == spellings[0]


def test_the_notice_goes_to_the_stored_address_never_to_the_spelling_typed(client, sent, clock, capsys):
    """The duplicate check ignores letter case, so a sign-up for PERSON.TEST@EXAMPLE.ORG finds the
    subscription of Person.Test@Example.org. Its notice, which lists the stored ZIP codes and whose
    headers carry the subscription's unsubscribe token, goes to the address that confirmed, never
    to the other spelling (a different mailbox where the part before the @ is case-sensitive)."""
    before = confirmed_subscriber(client)
    clock.advance(COOLDOWN)
    assert post(client, signup(email="PERSON.TEST@EXAMPLE.ORG"), ip="198.51.100.9").json() == OK
    notice = sent[-1]
    assert kind(notice) == "notice" and notice["to"] == EMAIL
    assert crypto.decrypt_email(rows()[0]["email_enc"]) == EMAIL
    assert rows()[0]["unsubscribe_token"] == before["unsubscribe_token"]
    assert "P***@E***.org" in capsys.readouterr().out


def test_a_new_link_goes_to_the_spelling_typed_which_then_gets_the_alerts(client, sent, clock):
    """For an unconfirmed address, a sign-up after the hour sends a new link to the address as
    typed this time and stores that spelling, so whoever confirms the newest link gets the alerts
    at the address it went to. Within the hour nothing is sent and the stored spelling stays, so the
    link already sent still goes with the address it was sent to."""
    post(client, signup())
    other = "person.test@EXAMPLE.org"
    assert post(client, signup(email=other), ip="198.51.100.9").json() == OK          # within the hour
    assert len(sent) == 1 and crypto.decrypt_email(rows()[0]["email_enc"]) == EMAIL
    clock.advance(COOLDOWN)
    assert post(client, signup(email=other), ip="198.51.100.10").json() == OK
    [row] = rows()
    assert len(sent) == 2 and kind(sent[-1]) == "confirmation" and sent[-1]["to"] == other
    assert crypto.decrypt_email(row["email_enc"]) == other and row["email_hash"] == crypto.email_hash(EMAIL)
    assert f"confirm?token={row['confirm_token']}" in sent[-1]["text"]


@pytest.mark.parametrize("failure", ["send error", "render error", "unreadable stored language"])
def test_a_notice_that_fails_never_raises_and_can_be_asked_for_again_at_once(client, env, clock, capsys, failure):
    """A notice whose send ended in an error, or that could not be rendered, is logged with the
    masked address. The answer is the usual one and none of the subscription's choices change, but
    its wait is lifted: for a subscriber who has had no alert yet, the notice is the way to the
    unsubscribe link, and a day is long. Once one has gone out, the next waits its day."""
    before = confirmed_subscriber(client)
    if failure == "unreadable stored language":
        with dbm.connect() as d:
            d._execute("UPDATE subscriptions SET language = ?", ("fr",))
        [before] = rows()
    sends = []

    def failed_send(to, subject, html, text, headers=None):
        sends.append(subject)
        return {"status": "error", "id": None, "error": "resend 500 application_error"}
    env.setattr(emailer, "send", failed_send)
    real_notice = email_render.already_signed_up_email
    if failure == "render error":
        def broken(*args, **kwargs):
            raise RuntimeError("could not render")
        env.setattr(email_render, "already_signed_up_email", broken)
    clock.advance(COOLDOWN)
    capsys.readouterr()
    r = post(client, signup(**OTHER_CHOICES), ip="198.51.100.9")
    assert r.status_code == 200 and r.json() == OK
    lifted = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock.now - LATER))
    assert rows() == [{**before, "updated_at": lifted}]
    detail = {"send error": "resend 500 application_error", "render error": "RuntimeError",
              "unreadable stored language": "ValueError"}[failure]
    out = capsys.readouterr().out
    assert f"[alerts] already-signed-up notice to P***@E***.org: error ({detail}); resend cooldown lifted\n" in out
    assert "person.test" not in out.lower() and len(sends) == (1 if failure == "send error" else 0)
    # A minute later the trouble is over: the next sign-up sends the notice, and then the day counts.
    if failure == "unreadable stored language":
        with dbm.connect() as d:
            d._execute("UPDATE subscriptions SET language = ?", ("es",))
    env.setattr(email_render, "already_signed_up_email", real_notice)
    delivered = []
    env.setattr(emailer, "send", lambda to, *a, **k: delivered.append(to) or {"status": "sent", "id": "re_1", "error": None})
    for wait, total in ((60, 1), (LATER - 1, 1), (1, 2)):
        clock.advance(wait)
        assert post(client, signup(**OTHER_CHOICES), ip=f"198.51.100.{20 + total}").json() == OK
        assert len(delivered) == total
    [row] = rows()
    assert {k: v for k, v in row.items() if k not in ("updated_at", "language")} == {
        k: v for k, v in before.items() if k not in ("updated_at", "language")}


def test_after_a_failed_first_email_the_waits_start_with_the_first_that_goes_out(client, env, clock):
    """The first link never went out and the person comes back two hours later. If that second try gets
    lost, they can ask again an hour later, as after any first email; from then on once a day."""
    outcome, delivered = {"status": "error"}, []

    def send(to, subject, html, text, headers=None):
        if outcome["status"] == "sent":
            delivered.append(clock.now)
        return {"id": None, "error": "resend 500 application_error" if outcome["status"] == "error" else None, **outcome}
    env.setattr(emailer, "send", send)
    start = clock.now
    assert post(client, signup()).json() == OK and delivered == []
    outcome["status"] = "sent"
    hour = 3600
    for i, at in enumerate((2 * hour, 3 * hour - 1, 3 * hour, 4 * hour, 27 * hour - 1, 27 * hour)):
        clock.now = start + at
        assert post(client, signup(), ip=f"198.51.100.{i + 30}").json() == OK
    assert [t - start for t in delivered] == [2 * hour, 3 * hour, 27 * hour]


@pytest.mark.parametrize("state", ["unconfirmed", "confirmed"])
@pytest.mark.parametrize("address", ["first.last@gmail.com", "name+air@example.org"])
def test_an_address_stored_before_tags_and_dots_stopped_counting_is_still_known(client, sent, clock, address, state):
    """Until December 24, 2026 the hash kept a tag and Gmail's dots. Its owner types the same address
    again: it is the same subscription, and from then on any spelling of the inbox finds it."""
    post(client, signup(email=address))
    if state == "confirmed":
        press_confirm(client, rows()[0]["confirm_token"])
    with dbm.connect() as d:
        d._execute("UPDATE subscriptions SET email_hash = ?", (crypto.former_email_hash(address),))
    [before] = rows()
    assert before["email_hash"] != crypto.email_hash(address)
    clock.advance(60)                                                 # within the wait: no email, but found
    assert post(client, signup(email=address), ip="198.51.100.40").json() == OK
    [row] = rows()
    assert row == {**before, "email_hash": crypto.email_hash(address)} and len(sent) == 1
    clock.advance(COOLDOWN)
    other = {"first.last@gmail.com": "firstlast@gmail.com", "name+air@example.org": "Name@Example.org"}[address]
    assert post(client, signup(email=other), ip="198.51.100.41").json() == OK
    assert len(rows()) == 1 and rows()[0]["id"] == before["id"]
    assert kind(sent[-1]) == ("notice" if state == "confirmed" else "confirmation") and len(sent) == 2


def test_a_signup_for_a_confirmed_address_still_deletes_expired_signups(client, sent, clock):
    """The 7-day expiry runs on every accepted sign-up, also one for a confirmed address that
    sends nothing. It deletes unconfirmed sign-ups only: a confirmed row stays, however long ago
    its last sign-up email (updated_at) went out."""
    confirmed = confirmed_subscriber(client)
    old = "2020-01-01T00:00:00Z"
    with dbm.connect() as d:
        d.add_subscription({"email_enc": "x", "email_hash": "old", "zips": [], "language": "en",
                            "level": "sensitive", "is_adult": True, "confirm_token": "c" * 43,
                            "unsubscribe_token": "u" * 43, "created_at": old, "updated_at": old})
    assert len(rows()) == 2
    assert post(client, signup(**OTHER_CHOICES), ip="198.51.100.9").json() == OK   # within its hour
    assert rows() == [confirmed] and len(sent) == 1
    clock.advance(30 * 86400)                                         # a month on, a sign-up for someone else
    assert post(client, signup(email="new.person@example.org"), ip="198.51.100.10").json() == OK
    assert len(rows()) == 2 and rows()[0] == confirmed                # the confirmed row stays, unchanged


def test_a_honeypot_signup_with_a_confirmed_address_changes_and_sends_nothing(client, sent, clock):
    before = confirmed_subscriber(client)
    attempts = rows("signup_attempts")
    clock.advance(COOLDOWN)                                           # a notice would be due
    r = post(client, signup(website="https://spam.example", **OTHER_CHOICES), ip="198.51.100.9")
    assert r.status_code == 200 and r.json() == OK
    assert rows() == [before] and rows("signup_attempts") == attempts and len(sent) == 1


# ── Sign-ups are taken only when their email would really go out ─────────────
@pytest.fixture
def gate(env):
    """The real rule (api.signups_closed and api.signups_open), with emailer.send replaced so
    nothing can reach Resend. Returns the addresses the API handed to send."""
    env.setattr(api, "signups_closed", REAL_SIGNUPS_CLOSED)
    env.setattr(api, "signups_open", REAL_SIGNUPS_OPEN)
    sent_to = []

    def send(to, subject, html, text, headers=None):
        sent_to.append(to)
        return {"status": "sent", "id": "re_test", "error": None}
    env.setattr(emailer, "send", send)
    return sent_to


def sending(env, to_subscribers: bool) -> None:
    """Dry run off and Resend set up, with email to every subscriber or to the test inbox only."""
    env.setenv("ALERTS_DRY_RUN", "false")
    env.setenv("ALERTS_SEND_TO_SUBSCRIBERS", "true" if to_subscribers else "false")
    env.setenv("RESEND_API_KEY", "re_not_a_real_key")
    env.setenv("ALERTS_FROM_EMAIL", "alerts@example.org")


def assert_not_open(r, sent_to, recorded: int = 0) -> None:
    """The "not open yet" answer, with nothing stored or sent, and `recorded` sign-ups recorded (none
    while sign-up is closed to every address)."""
    assert r.status_code == 503 and r.json() == {"detail": "not_configured"}
    assert rows() == [] and len(rows("signup_attempts")) == recorded and sent_to == []


def test_while_dry_run_is_on_sign_up_is_not_open(client, gate):
    """In dry run the confirmation would only be printed, so the usual answer ("check your email")
    would be false: the Alerts tab says "Sign-up is not open yet" instead."""
    assert_not_open(post(client, signup()), gate)


@pytest.mark.parametrize("missing", ["RESEND_API_KEY", "ALERTS_FROM_EMAIL"])
def test_without_resend_sign_up_is_not_open(client, gate, env, missing):
    sending(env, to_subscribers=True)
    env.delenv(missing)
    assert_not_open(post(client, signup()), gate)


@pytest.mark.parametrize("inbox", [None, "", "   "])
def test_with_email_for_the_test_inbox_only_and_none_set_sign_up_is_closed_to_everyone(client, gate, env, inbox):
    """Dry run off and Resend set up, but email goes only to the test inbox and ALERTS_TEST_INBOX is
    unset or blank: no confirmation could go to anyone, so, as in dry run, every sign-up gets "not
    open yet" at once and nothing is recorded. No sign-up fills a limit, so the sixth from one IP
    still gets 503, not 429."""
    sending(env, to_subscribers=False)
    if inbox is not None:
        env.setenv("ALERTS_TEST_INBOX", inbox)
    for k in range(C.SIGNUPS_PER_IP_PER_HOUR + 1):
        assert_not_open(post(client, signup(email=f"person{k}@example.org")), gate)


def test_while_email_goes_only_to_the_test_inbox_only_it_can_sign_up(client, gate, env):
    sending(env, to_subscribers=False)
    env.setenv("ALERTS_TEST_INBOX", "person.test@example.org")
    assert_not_open(post(client, signup(email="someone.else@example.org")), gate, recorded=1)
    r = post(client, signup())                                      # EMAIL: the test inbox, other letter case
    assert r.status_code == 200 and r.json() == OK
    assert len(rows()) == 1 and gate == [EMAIL] and len(rows("signup_attempts")) == 2


def test_guesses_at_the_test_inbox_count_toward_the_sign_up_limits(client, gate, env):
    """While email goes only to the test inbox, the answer tells whether an address is the test
    inbox (503 for any other), so it comes only after the sign-up limits and each such sign-up
    counts toward them: after 5 from one IP in an hour, every address from that IP, the test inbox
    too, gets 429, so the guesses stop there."""
    sending(env, to_subscribers=False)
    env.setenv("ALERTS_TEST_INBOX", "person.test@example.org")
    for k in range(C.SIGNUPS_PER_IP_PER_HOUR):
        r = post(client, signup(email=f"guess{k}@example.org"))
        assert (r.status_code, r.json()) == (503, {"detail": "not_configured"})
    assert rows() == [] and len(rows("signup_attempts")) == C.SIGNUPS_PER_IP_PER_HOUR
    for email in ("guess9@example.org", EMAIL):
        r = post(client, signup(email=email))
        assert (r.status_code, r.json()) == (429, {"detail": "rate_limited"})
    assert rows() == [] and gate == [] and len(rows("signup_attempts")) == C.SIGNUPS_PER_IP_PER_HOUR
    r = post(client, signup(), ip="198.51.100.77")                  # from another IP the test inbox signs up
    assert r.status_code == 200 and r.json() == OK and gate == [EMAIL]


def test_once_email_goes_to_every_subscriber_anyone_can_sign_up(client, gate, env):
    sending(env, to_subscribers=True)
    r = post(client, signup(email="someone.else@example.org"))
    assert r.status_code == 200 and r.json() == OK
    assert len(rows()) == 1 and gate == ["someone.else@example.org"]


def test_with_resends_test_sender_sign_up_is_open_to_the_test_inbox_only(client, gate, env):
    """Resend's onboarding@resend.dev delivers only to the account's own address. If email were opened to
    everyone before the sender is changed, people would be told to look for an email that never comes."""
    sending(env, to_subscribers=True)
    env.setenv("ALERTS_FROM_EMAIL", "Shared Skies Alerts <onboarding@resend.dev>")
    env.setenv("ALERTS_TEST_INBOX", "person.test@example.org")
    assert_not_open(post(client, signup(email="someone.else@example.org")), gate, recorded=1)
    assert post(client, signup()).json() == OK and gate == [EMAIL]


def test_a_bot_still_gets_the_usual_answer_while_sign_up_is_not_open(client, gate):
    r = post(client, signup(website="https://spam.example"))
    assert r.status_code == 200 and r.json() == OK and rows() == [] and gate == []


# ── Confirm ──────────────────────────────────────────────────────────────────
def test_opening_the_confirm_link_confirms_nobody_and_its_page_presses_the_button(client):
    """Anti-spam software often opens the links in an email on its own, and anyone can type another
    person's address into the form. So a GET changes nothing: its page sends a form to its own address (a
    form with no action attribute submits to its page's URL), by itself in a browser, or by its button."""
    post(client, signup())
    [row] = rows()
    for _ in range(2):
        r = client.get(f"/api/alerts/confirm?token={row['confirm_token']}")
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
        assert rows() == [row]
    assert "Turn on your air alerts?" in r.text and "¿Activar sus alertas del aire?" in r.text
    assert r.text.count('<form method="post"><button class="button" type="submit">') == 2
    assert ">Confirm my alerts</button>" in r.text and ">Confirmar mis alertas</button>" in r.text
    assert r.text.count("<script>") == 1 and "<script>document.forms[0].submit()</script>" in r.text
    assert "action=" not in r.text and row["confirm_token"] not in r.text and "75212" not in r.text
    assert r.headers["referrer-policy"] == "no-referrer" and r.headers["cache-control"] == "no-store"
    assert "\u2014" not in r.text
    # Once it is confirmed the link shows that the alerts are on, with no button and no ZIP codes.
    assert "Your air alerts are on" in press_confirm(client, row["confirm_token"]).text
    after = rows()
    r = client.get(f"/api/alerts/confirm?token={row['confirm_token']}")
    assert r.status_code == 200 and "Your air alerts are on" in r.text and "75212" not in r.text
    assert "<form" not in r.text and "<script" not in r.text and rows() == after


def test_the_thank_you_page_promises_only_what_the_chosen_level_gets(client):
    """Forecasts are only ever for orange air, which "everyone" (red and up) does not get: no early
    warning for them."""
    post(client, signup(level="everyone"))
    text = press_confirm(client, rows()[0]["confirm_token"]).text
    assert "when a sensor near your ZIP codes shows red air (Unhealthy) or worse, and again when it improves." in text
    assert "muestre aire en nivel rojo (Insalubre) o peor, y otra vez cuando mejore." in text
    assert "may turn" not in text and "pueda volverse" not in text and "75212 (Home), 75216" in text
    assert "shows red air" in client.get(f"/api/alerts/confirm?token={rows()[0]['confirm_token']}").text


def test_confirm_shows_a_bilingual_thank_you_page(client):
    post(client, signup())
    [row] = rows()
    r = press_confirm(client, row["confirm_token"])
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "Your air alerts are on" in r.text and "Sus alertas del aire están activadas" in r.text
    # What the alerts are, as they really go out: forecast or sensor-first alerts, then the improving note.
    assert ("may turn unhealthy or a sensor already shows it, and again when it improves." in r.text
            and "pueda volverse insalubre o un sensor ya lo muestre, y otra vez cuando mejore." in r.text)
    assert "75212 (Home), 75216" in r.text and "75212 (Casa), 75216" in r.text
    assert re.findall(r'href="([^"]*)"', r.text) == ["https://site.example/?tab=alerts",
                                                     "https://site.example/?tab=alerts&amp;lang=es"]
    assert r.headers["referrer-policy"] == "no-referrer" and r.headers["cache-control"] == "no-store"
    assert "\u2014" not in r.text
    [after] = rows()
    assert after["confirmed"] is True and after["confirmed_at"]
    assert "newly_confirmed" not in after                                         # not a column
    again = press_confirm(client, row['confirm_token'])       # a second click is fine
    assert again.status_code == 200 and rows()[0]["confirmed_at"] == after["confirmed_at"]
    # ...but lists no ZIP codes: only the press that confirms does (a used link may turn up in a
    # forwarded email or a browser's history).
    assert "Your air alerts are on" in again.text and "Sus alertas del aire están activadas" in again.text
    assert "75212" not in again.text and "75216" not in again.text and "Your ZIP codes" not in again.text


@pytest.mark.parametrize("query", ["?token=" + "A" * 43, "?token=short", "?token=../../etc/passwd", "", "?token="])
@pytest.mark.parametrize("method", ["get", "post"])
def test_confirm_with_a_bad_token_shows_the_invalid_page(client, method, query):
    r = getattr(client, method)("/api/alerts/confirm" + query)
    assert r.status_code == 404 and r.headers["content-type"].startswith("text/html")
    assert "This link is not valid" in r.text and "Este enlace no es válido" in r.text
    # A used link keeps working, so the page never says that links are single-use.
    assert "already been used" not in r.text and "ya se usó" not in r.text
    assert "use the link in the newest email" in r.text and "use el enlace del correo más reciente" in r.text


def test_a_replaced_confirm_link_shows_the_invalid_page(client, clock):
    post(client, signup())
    [first] = rows()
    clock.advance(COOLDOWN)
    post(client, signup())                                          # a new link: the old one stops working
    for r in (client.get(f"/api/alerts/confirm?token={first['confirm_token']}"),
              press_confirm(client, first["confirm_token"])):
        assert r.status_code == 404 and "This link is not valid" in r.text
    assert rows()[0]["confirmed"] is False


# ── Unsubscribe ──────────────────────────────────────────────────────────────
def test_unsubscribe_get_and_post_delete_the_row_at_once(client):
    post(client, signup(email="one@example.org"))
    post(client, signup(email="two@example.org"))
    one, two = rows()

    r = client.get(f"/api/alerts/unsubscribe?token={one['unsubscribe_token']}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "You are unsubscribed and your information is deleted" in r.text
    assert "Su suscripción está cancelada y su información se borró" in r.text
    assert [x["id"] for x in rows()] == [two["id"]]

    # RFC 8058 one-click: the mail client POSTs this form body to the List-Unsubscribe URL.
    r = client.post(f"/api/alerts/unsubscribe?token={two['unsubscribe_token']}",
                    content="List-Unsubscribe=One-Click",
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert rows() == []


@pytest.mark.parametrize("token", ["A" * 43, "bad", ""])
def test_unsubscribe_unknown_tokens_say_that_the_link_is_no_longer_in_use(client, token):
    """Not "you are unsubscribed and your information is deleted": nothing was deleted."""
    for r in (client.get(f"/api/alerts/unsubscribe?token={token}"),
              client.post(f"/api/alerts/unsubscribe/one-click?token={token}")):
        assert r.status_code == 200 and "You are unsubscribed" not in r.text
        assert "This link is no longer in use" in r.text and "Este enlace ya no está en uso" in r.text
        assert "use the Unsubscribe link in the newest one" in r.text and "\u2014" not in r.text
    r = client.post(f"/api/alerts/unsubscribe?token={token}")
    assert r.status_code == 200 and r.json() == {"ok": True}


def test_an_old_emails_unsubscribe_link_never_claims_that_the_new_subscription_is_gone(client):
    """Unsubscribed, then signed up again: a link from an email before that has the old token."""
    post(client, signup())
    old = f"/api/alerts/unsubscribe/one-click?token={rows()[0]['unsubscribe_token']}"
    assert "You are unsubscribed" in client.post(old).text and rows() == []
    assert "This link is no longer in use" in client.post(old).text            # a second press
    post(client, signup())
    [again] = rows()
    press_confirm(client, again["confirm_token"])
    text = client.post(old).text
    assert "This link is no longer in use" in text and "You are unsubscribed" not in text
    assert rows()[0]["confirmed"] is True
    assert "You are unsubscribed" in client.post(old.split("=")[0] + "=" + again["unsubscribe_token"]).text
    assert rows() == []


def test_a_confirmed_subscriber_can_unsubscribe_through_the_confirmation_emails_header(client, sent):
    post(client, signup())
    [row] = rows()
    press_confirm(client, row['confirm_token'])
    link = sent[0]["headers"]["List-Unsubscribe"].strip("<>").replace("https://api.example", "")
    r = client.post(link)
    assert r.status_code == 200 and "You are unsubscribed" in r.text
    assert rows() == []


def test_a_get_on_the_header_address_deletes_nothing_and_shows_one_button(client):
    """Anti-spam software often fetches the URLs in mail headers on its own (RFC 8058, section 1),
    so a GET on the List-Unsubscribe address only shows a page whose button POSTs to the same
    address (a form with no action attribute submits to its page's URL, query string included)."""
    post(client, signup())
    [row] = rows()
    link = f"/api/alerts/unsubscribe/one-click?token={row['unsubscribe_token']}"
    for _ in range(2):
        r = client.get(link)
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
        assert rows() == [row]
    assert "Unsubscribe from Shared Skies Alerts?" in r.text
    assert "¿Cancelar su suscripción a Shared Skies Alerts?" in r.text
    assert r.text.count('<form method="post"><button class="button" type="submit">') == 2
    assert ">Unsubscribe</button>" in r.text and ">Cancelar la suscripción</button>" in r.text
    assert "action=" not in r.text and row["unsubscribe_token"] not in r.text
    assert r.headers["referrer-policy"] == "no-referrer" and r.headers["cache-control"] == "no-store"
    assert "\u2014" not in r.text
    # The sign-up is still there and can be confirmed.
    assert press_confirm(client, row['confirm_token']).status_code == 200
    assert rows()[0]["confirmed"] is True
    # The button's POST deletes it.
    r = client.post(link)
    assert r.status_code == 200 and "You are unsubscribed and your information is deleted" in r.text
    assert rows() == []


def test_someone_who_types_a_subscribers_address_cannot_unsubscribe_it_through_a_mail_filter(client, sent, clock):
    """The "already signed up" notice goes out when anyone types a confirmed subscriber's address
    into the form. A mail filter that fetches its List-Unsubscribe URL (a GET) deletes nothing."""
    before = confirmed_subscriber(client)
    clock.advance(COOLDOWN)
    assert post(client, signup(), ip="198.51.100.9").json() == OK
    notice = sent[-1]
    assert kind(notice) == "notice"
    link = notice["headers"]["List-Unsubscribe"].strip("<>").replace("https://api.example", "")
    assert client.get(link).status_code == 200
    [after] = rows()
    assert after["confirmed"] is True and after["unsubscribe_token"] == before["unsubscribe_token"]


@pytest.mark.parametrize("token", ["A" * 43, "bad", ""])
def test_opening_the_one_click_address_shows_the_same_page_for_any_token(client, token):
    post(client, signup())
    known = client.get(f"/api/alerts/unsubscribe/one-click?token={rows()[0]['unsubscribe_token']}")
    r = client.get(f"/api/alerts/unsubscribe/one-click?token={token}")
    assert r.status_code == 200 and r.text == known.text and len(rows()) == 1


# ── Status ───────────────────────────────────────────────────────────────────
class FakeClock:
    """Stands in for the time module inside alerts.api."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def time(self):
        return 1_766_300_400.0 + self.now


def _write_status(zip_code, nowcast, updated_at):
    with dbm.connect() as d:
        d.init()
        d.upsert_alert_status(zip_code, {"zip": zip_code, "status": "ok", "nowcast": nowcast}, updated_at)


def test_status_is_read_from_the_table_and_cached_for_five_minutes(client, env):
    clock = FakeClock()
    env.setattr(api, "time", clock)
    assert client.get("/api/alerts/status").json() == {"updated_at": None, "zips": {}}
    api.clear_status_cache()

    _write_status("75212", 18.2, "2026-12-21T04:07:31Z")
    _write_status("75216", 12.0, "2026-12-21T04:07:35Z")
    first = client.get("/api/alerts/status")
    assert first.status_code == 200 and first.headers["content-type"] == "application/json"
    assert first.json() == {"updated_at": "2026-12-21T04:07:35Z", "zips": {
        "75212": {"zip": "75212", "status": "ok", "nowcast": 18.2, "updated_at": "2026-12-21T04:07:31Z"},
        "75216": {"zip": "75216", "status": "ok", "nowcast": 12.0, "updated_at": "2026-12-21T04:07:35Z"}}}

    _write_status("75212", 40.0, "2026-12-21T05:07:31Z")
    clock.now += C.STATUS_CACHE_S - 1
    assert client.get("/api/alerts/status").json() == first.json()          # still the cached answer
    clock.now += 2
    fresh = client.get("/api/alerts/status").json()
    assert fresh["zips"]["75212"]["nowcast"] == 40.0 and fresh["updated_at"] == "2026-12-21T05:07:31Z"


def test_status_serves_stale_data_rather_than_nothing(client, env, capsys):
    clock = FakeClock()
    env.setattr(api, "time", clock)
    _write_status("75212", 18.2, "2026-12-21T04:07:31Z")
    good = client.get("/api/alerts/status").json()
    env.setenv("DATABASE_URL", "postgresql://nobody:SECRETPW@127.0.0.1:1/none?connect_timeout=1")
    clock.now += C.STATUS_CACHE_S + 1
    stale = client.get("/api/alerts/status")
    assert stale.status_code == 200 and stale.json() == good
    api.clear_status_cache()
    down = client.get("/api/alerts/status")
    assert down.status_code == 503 and down.json() == {"detail": "unavailable"}
    out = capsys.readouterr().out
    assert "status read failed" in out and "SECRETPW" not in out


# ── Replay ───────────────────────────────────────────────────────────────────
EVENT = {"event_id": "s123456_20260704T2100", "title": "Fourth of July fireworks, ZIP 75216",
         "title_es": "Fuegos artificiales del 4 de julio, código postal 75216", "sensor_index": 123456,
         "zip": "75216", "onset_local": "2026-07-04T21:00", "threshold": 0.31,
         "hours": [{"offset_h": -12, "nowcast": 12.3, "prob": 0.04, "alert": False, "reason": None}]}


@pytest.fixture
def replay_dir(env, tmp_path):
    folder = tmp_path / "replay"
    folder.mkdir()
    (folder / f"{EVENT['event_id']}.json").write_text(json.dumps(EVENT), encoding="utf-8")
    (folder / "notes.json").write_text(json.dumps({"not": "a replay"}), encoding="utf-8")
    (folder / "broken.json").write_text("{", encoding="utf-8")
    (tmp_path / "secret.json").write_text(json.dumps({"secret": "do not serve"}), encoding="utf-8")
    env.setattr(C, "REPLAY", folder)
    return folder


def test_replay_list_and_event(client, replay_dir):
    assert client.get("/api/alerts/replay").json() == [{
        "event_id": EVENT["event_id"], "title": EVENT["title"], "title_es": EVENT["title_es"],
        "zip": "75216", "onset_local": "2026-07-04T21:00"}]
    r = client.get(f"/api/alerts/replay/{EVENT['event_id']}")
    assert r.status_code == 200 and r.headers["content-type"] == "application/json"
    assert r.json() == EVENT


@pytest.mark.parametrize("path", [
    "missing_event", "bad.id", "%2E%2E", "..%2Fsecret", "%2E%2E%2Fsecret", "x" * 81, "secret%00",
])
def test_replay_rejects_bad_ids_and_missing_files(client, replay_dir, path):
    r = client.get(f"/api/alerts/replay/{path}")
    assert r.status_code == 404 and "do not serve" not in r.text


def test_replay_ids_are_checked_before_any_file_is_opened():
    assert api._replay_path("../secret") is None
    assert api._replay_path("..") is None
    assert api._replay_path("a/b") is None
    assert api._replay_path("") is None
    assert api._replay_path("ok_id-1") is None                      # valid, but no such file


def test_replay_list_without_a_folder(client, env, tmp_path):
    env.setattr(C, "REPLAY", tmp_path / "nowhere")
    assert client.get("/api/alerts/replay").json() == []


# ── Admin ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("path", ["/api/alerts/admin/messages", "/api/alerts/admin/summary"])
def test_admin_needs_the_token(client, env, path):
    r = client.get(path, headers={"Authorization": "Bearer anything"})
    assert r.status_code == 503 and r.json() == {"detail": "not_configured"}
    env.setenv("ADMIN_TOKEN", "admin-token-for-tests")
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic admin-token-for-tests"},
                    {"Authorization": "admin-token-for-tests"}):
        r = client.get(path, headers=headers)
        assert r.status_code == 401 and r.json() == {"detail": "unauthorized"}
        assert r.headers["www-authenticate"] == "Bearer"
    assert client.get(path, headers={"Authorization": "Bearer admin-token-for-tests"}).status_code == 200
    assert client.get(path, headers={"authorization": "bearer  admin-token-for-tests "}).status_code == 200


def test_admin_messages_and_summary(client, env):
    env.setenv("ADMIN_TOKEN", "admin-token-for-tests")
    auth = {"Authorization": "Bearer admin-token-for-tests"}
    post(client, signup())
    with dbm.connect() as d:
        d.init()
        d.log_message({"zip": "75212", "level": "orange", "kind": "forecast", "passed": False,
                       "reasons": ["digits"], "used": "template", "en": "a", "es": "b"})
        d.log_message({"zip": "75216", "level": "red", "kind": "sensor_first", "passed": True,
                       "reasons": [], "used": "ai", "en": "c", "es": "d"})
        alert_id = d.insert_alert("75212", "orange", 1_766_300_400, "forecast", {})
        d.record_send(alert_id, rows()[0]["id"], "both", "dry_run")

    messages = client.get("/api/alerts/admin/messages", headers=auth).json()["messages"]
    assert [m["zip"] for m in messages] == ["75216", "75212"]              # newest first
    assert messages[1]["reasons"] == ["digits"] and messages[1]["passed"] is False
    assert len(client.get("/api/alerts/admin/messages?limit=1", headers=auth).json()["messages"]) == 1
    assert len(client.get("/api/alerts/admin/messages?limit=0", headers=auth).json()["messages"]) == 1

    summary = client.get("/api/alerts/admin/summary", headers=auth).json()
    assert summary["subscriptions"] == {"total": 1, "confirmed": 0, "unconfirmed": 1}
    assert summary["alerts"] == {"total": 1, "by_level": {"orange": 1}}
    assert summary["sends"] == {"total": 1, "by_status": {"dry_run": 1}}
    assert summary["messages"] == {"total": 2, "passed": 1, "by_used": {"template": 1, "ai": 1}}
    everything = json.dumps(messages) + json.dumps(summary)
    assert "email" not in everything and EMAIL.lower() not in everything.lower()


# ── Logs never hold a full address ───────────────────────────────────────────
def test_logs_never_hold_a_full_address(client, env, capsys):
    post(client, signup())                                    # dry run: the masked summary
    set_last_email(COOLDOWN + 60)                             # so the next sign-up sends a new link
    env.setenv("ALERTS_DRY_RUN", "false")                     # no test inbox: blocked, one masked line
    post(client, signup(level="everyone"))
    [row] = rows()
    press_confirm(client, row['confirm_token'])
    post(client, signup())                                    # confirmed within its hour: nothing
    set_last_email(COOLDOWN + 60)
    post(client, signup())                                    # confirmed after its hour: a notice, blocked
    client.get(f"/api/alerts/unsubscribe?token={row['unsubscribe_token']}")
    captured = capsys.readouterr()
    logs = (captured.out + captured.err).lower()
    assert "confirmation email to p***@e***.org: blocked_not_test_inbox" in logs
    assert logs.count("already-signed-up notice to p***@e***.org: blocked_not_test_inbox\n") == 1
    assert EMAIL.lower() not in logs and "person.test" not in logs


# ── The access log never holds a token ───────────────────────────────────────
ACCESS_FORMAT = '%s - "%s %s HTTP/%s" %d'              # how uvicorn logs each request
TOKEN = "Tok3n_0123456789-abcdefghijklmnopqrstuvwxyzAB"


class Lines(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def test_access_log_lines_show_no_tokens():
    access = logging.getLogger("uvicorn.access")
    handler, level, disabled = Lines(), access.level, access.disabled
    access.addHandler(handler)
    access.setLevel(logging.INFO)
    access.disabled = False
    try:
        for method, path in (("GET", f"/api/alerts/confirm?token={TOKEN}"),
                             ("POST", f"/api/alerts/unsubscribe?token={TOKEN}"),
                             ("GET", f"/api/alerts/unsubscribe?lang=es&token={TOKEN}&x=1"),
                             ("GET", f"/api/alerts/unsubscribe/one-click?token={TOKEN}"),
                             ("POST", f"/api/alerts/unsubscribe/one-click?token={TOKEN}"),
                             ("GET", "/api/alerts/status")):
            access.info(ACCESS_FORMAT, "203.0.113.5:51234", method, path, "1.1", 200)
    finally:
        access.removeHandler(handler)
        access.setLevel(level)
        access.disabled = disabled
    assert handler.lines == [
        '203.0.113.5:51234 - "GET /api/alerts/confirm?token=*** HTTP/1.1" 200',
        '203.0.113.5:51234 - "POST /api/alerts/unsubscribe?token=*** HTTP/1.1" 200',
        '203.0.113.5:51234 - "GET /api/alerts/unsubscribe?lang=es&token=***&x=1 HTTP/1.1" 200',
        '203.0.113.5:51234 - "GET /api/alerts/unsubscribe/one-click?token=*** HTTP/1.1" 200',
        '203.0.113.5:51234 - "POST /api/alerts/unsubscribe/one-click?token=*** HTTP/1.1" 200',
        '203.0.113.5:51234 - "GET /api/alerts/status HTTP/1.1" 200',
    ]


@pytest.mark.parametrize("msg, args", [
    ("%s %s", ("GET", f"/api/alerts/confirm?token={TOKEN}")),                       # two arguments
    (ACCESS_FORMAT + " %s", ("a", "GET", f"/x?token={TOKEN}", "1.1", 200, "more")),  # six
    (ACCESS_FORMAT, ("a", "GET", f"/x?token={TOKEN}".encode(), "1.1", 200)),        # a path that is not text
    ("%(path)s", ({"path": f"/x?token={TOKEN}"},)),                                 # named arguments
    (f"token={TOKEN} in the message itself", None),                                 # no arguments
    (ACCESS_FORMAT, ("a", "GET", "/api/alerts/status", "1.1", 200)),                # no token
])
def test_the_access_log_filter_leaves_other_records_alone(msg, args):
    record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, msg, args, None)
    args_before, message_before = record.args, record.getMessage()
    assert api._AccessLogTokenFilter().filter(record) is True                       # never drops a line
    assert record.args is args_before and record.getMessage() == message_before


def test_the_access_log_filter_is_attached_once():
    api.install_access_log_filter()
    api.install_access_log_filter()
    filters = logging.getLogger("uvicorn.access").filters
    assert sum(bool(getattr(f, "redacts_alerts_tokens", False)) for f in filters) == 1


# In a fresh interpreter: reloading the module (as a reloading server does) adds no second filter,
# and uvicorn's own logging setup at start-up (uvicorn.config.LOGGING_CONFIG, in short) replaces
# the handlers but keeps the filter.
ACCESS_LOG_PROBE = """
import importlib, logging, logging.config
import alerts.api as api
importlib.reload(api)
importlib.reload(api)
api.install_access_log_filter()
logging.config.dictConfig({
    "version": 1, "disable_existing_loggers": False,
    "formatters": {"access": {"format": "%(levelname)s: %(message)s"}},
    "handlers": {"access": {"class": "logging.StreamHandler", "formatter": "access",
                            "stream": "ext://sys.stdout"}},
    "loggers": {"uvicorn.access": {"handlers": ["access"], "level": "INFO", "propagate": False}},
})
access = logging.getLogger("uvicorn.access")
print(sum(bool(getattr(f, "redacts_alerts_tokens", False)) for f in access.filters), flush=True)
access.info('%s - "%s %s HTTP/%s" %d', "203.0.113.5:51234", "GET",
            "/api/alerts/confirm?token=Secret_token_0123456789", "1.1", 200)
"""


def test_the_access_log_filter_survives_reloads_and_uvicorns_logging_setup():
    result = _python(ACCESS_LOG_PROBE)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "1", 'INFO: 203.0.113.5:51234 - "GET /api/alerts/confirm?token=*** HTTP/1.1" 200']


# ── The web service stays light ──────────────────────────────────────────────
HEAVY = ("pandas", "numpy", "lightgbm", "sklearn", "anthropic", "shap", "matplotlib", "shapely",
         "textstat", "nltk", "alerts.aqi", "cryptography", "psycopg")


def _python(code: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("DATABASE_URL", "EMAIL_", "ADMIN_TOKEN", "ALERTS_"))}
    return subprocess.run([sys.executable, "-c", code], cwd=C.REPO, env=env, capture_output=True,
                          text=True, timeout=180)


def test_importing_the_api_loads_nothing_heavy():
    result = _python("import sys, alerts.api\n"
                     f"print(','.join(m for m in {HEAVY!r} if m in sys.modules))")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""


# Requests through the real backend app (no lifespan, so no model is loaded) that never open a
# database: they show that /api/alerts/... reaches the alerts router and not another route.
BACKEND_PROBE = """
import json
import backend.main as m
from fastapi.testclient import TestClient
c = TestClient(m.app)
paths = sorted(p for p in m.app.openapi()["paths"] if p.startswith("/api/alerts"))
r1 = c.get("/api/alerts/confirm?token=bad")
r2 = c.post("/api/alerts/unsubscribe?token=bad")
r3 = c.get("/api/alerts/admin/summary")
r4 = c.get("/api/alerts/replay")
print(json.dumps({"paths": paths, "confirm": [r1.status_code, "This link is not valid" in r1.text],
                  "unsubscribe": [r2.status_code, r2.text], "admin": [r3.status_code, r3.text],
                  "replay": [r4.status_code, isinstance(r4.json(), list) if r4.status_code == 200 else None]}))
"""


def test_backend_mounts_the_alerts_router():
    pytest.importorskip("pandas")
    result = _python(BACKEND_PROBE)
    assert result.returncode == 0, result.stderr
    got = json.loads(result.stdout.strip().splitlines()[-1])
    assert got["paths"] == sorted([
        "/api/alerts/subscribe", "/api/alerts/confirm", "/api/alerts/unsubscribe",
        "/api/alerts/unsubscribe/one-click", "/api/alerts/status", "/api/alerts/replay",
        "/api/alerts/replay/{event_id}", "/api/alerts/admin/messages", "/api/alerts/admin/summary"])
    assert got["confirm"] == [404, True]
    assert got["unsubscribe"] == [200, '{"ok":true}']
    assert got["admin"] == [503, '{"detail":"not_configured"}']
    assert got["replay"] == [200, True]


def test_backend_still_starts_if_the_alerts_package_fails():
    pytest.importorskip("pandas")
    result = _python("import sys\n"
                     "sys.modules['alerts.api'] = None\n"            # makes `from alerts.api import ...` fail
                     "import backend.main as m\n"
                     "from fastapi.testclient import TestClient\n"
                     "paths = [p for p in m.app.openapi()['paths'] if p.startswith('/api/alerts')]\n"
                     "print('alerts', len(paths), TestClient(m.app).get('/api/alerts/replay').status_code)")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.strip().splitlines()
    assert lines[-1] == "alerts 0 404"
    assert sum("WARNING: Shared Skies Alerts API not mounted" in line for line in lines) == 1
