"""The Shared Skies Alerts web API: sign-up, confirm, unsubscribe, status, replay and admin.

backend/main.py mounts `router`. Every endpoint is light: the database, email and small JSON files
only, never a model, pandas or numpy (the Render web service has 512 MB).

Endpoints (all under /api/alerts):

    POST /subscribe              Sign up. JSON body:
                                   {"email": "name@example.com",
                                    "zips": [{"zip": "75212", "label": "Home"}],   1 to 3 Dallas County
                                                       ZIPs from zip_index.json; label Home, School, Work,
                                                       Other or null
                                    "language": "both",      en | es | both (default both)
                                    "level": "sensitive",    sensitive (orange and up) | everyone (red and up)
                                    "is_adult": true,        must be true
                                    "website": ""}           hidden honeypot; a person leaves it empty
                                 200 {"ok": true, "status": "check_email"} for every address alike,
                                 so the answer never tells whether an address is subscribed:
                                 * a new address: stored, and a confirmation email is sent;
                                 * an unconfirmed one: preferences updated, and a new confirmation
                                   email with a new link (the old link stops working), sent to the
                                   address as typed this time, which replaces the stored spelling,
                                   unless the last confirmation email went out too short a time
                                   ago (an hour after the first one, a day after a later one:
                                   CONFIRM_RESEND_COOLDOWN_S, LATER_RESEND_COOLDOWN_S): then only
                                   the preferences change, the link already sent keeps working and
                                   no email goes out;
                                 * a confirmed one: none of its choices change (ZIP codes and
                                   labels, language, level, is_adult), nor its tokens or its
                                   confirmation, so whoever knows an address cannot change or stop
                                   its alerts. Instead the stored address (as it was confirmed,
                                   never another spelling of it) gets an "already signed up"
                                   notice, in its stored language and listing its stored ZIP
                                   codes, which says how to change them (unsubscribe, then sign up
                                   again). The first can go out an hour after the address was
                                   confirmed, each later one a day after the last: before that
                                   nothing changes and nothing is sent.
                                 A filled honeypot gets the same answer and nothing is stored or sent.
                                 400 {"detail": code}: invalid_request (not a JSON object),
                                 invalid_email, invalid_zips, invalid_language, invalid_level,
                                 must_be_adult. 413 invalid_request (a body over 16 KiB; a sign-up
                                 is well under 1 KiB). 429 rate_limited when a sign-up limit is
                                 reached (see "Sign-up limits" below), the same answer for every
                                 address. 503 not_configured when EMAIL_ENCRYPTION_KEY or
                                 EMAIL_HASH_PEPPER is missing, or when the sign-up's email would
                                 not go out: while dry run is on, Resend is not set up, or email
                                 goes only to ALERTS_TEST_INBOX and that is not set
                                 (signups_closed; nothing is stored, recorded or sent), and, while
                                 email goes only to ALERTS_TEST_INBOX, for any other address
                                 (signups_open). That last answer tells whether an address is the
                                 test inbox, so it comes only after the sign-up limits, and the
                                 sign-up is recorded and counts toward them; nothing is stored or
                                 sent.
    GET  /confirm?token=         The link in the confirmation email. It confirms nothing by itself,
                                 because anti-spam software often opens the links in an email: it
                                 shows a page (HTML, English and Spanish) that POSTs to the same
                                 address, in a browser at once, without JavaScript by its button.
                                 For a sign-up confirmed before: the thank-you page without the
                                 ZIP codes. An unknown or replaced token: "link not valid" page,
                                 status 404.
    POST /confirm?token=         Confirm a sign-up: thank-you page, which lists the ZIP codes only
                                 the first time. An unknown or replaced token: as above.
    GET  /unsubscribe?token=     Delete the subscription at once (one click, nothing to confirm):
                                 HTML page "You are unsubscribed and your information is deleted".
                                 The spec's address: the link in alert emails sent before December
                                 25, 2026, which has to keep working.
    POST /unsubscribe?token=     The same: 200 {"ok": true}.
    GET  /unsubscribe/one-click?token=
                                 The unsubscribe address in every email, as a link and in its
                                 List-Unsubscribe header. A GET here deletes nothing, because
                                 anti-spam software often opens the links in an email on its own
                                 (RFC 8058, section 1): it shows a page with one button, which POSTs
                                 to the same address.
    POST /unsubscribe/one-click?token=
                                 Delete the subscription at once: what a mail program sends when its
                                 reader asks it to unsubscribe (RFC 8058), and what the page's
                                 button sends. HTML page "You are unsubscribed ...".
                                 With all of these, a link whose subscription is already deleted (a
                                 second press, or an email from before the person unsubscribed and
                                 signed up again) gets the page "This link is no longer in use",
                                 status 200, instead of "You are unsubscribed ..."; POST
                                 /unsubscribe answers {"ok": true} either way.
    GET  /status                 {"updated_at": iso or null, "zips": {zip: payload}} from the
                                 alert_status table that the hourly job writes, cached in memory for
                                 5 minutes (served stale, rather than not at all, if the database is
                                 unreachable; 503 unavailable if there is nothing cached).
    GET  /replay                 The replay events available: [{"event_id", "title", "title_es",
                                 "zip", "onset_local"}].
    GET  /replay/{event_id}      One replay file, alerts/replay/<event_id>.json. event_id must match
                                 ^[A-Za-z0-9_-]{1,80}$; anything else, or a missing file: 404.
    GET  /admin/messages?limit=  Recent alert_messages rows (no subscriber data), newest first,
                                 limit 1 to 500 (default 50): {"messages": [...]}.
    GET  /admin/summary          Counts: subscriptions (total, confirmed), alerts by level, sends by
                                 status, message attempts.
                                 Both admin endpoints need "Authorization: Bearer <ADMIN_TOKEN>":
                                 401 unauthorized without it, 503 not_configured if ADMIN_TOKEN is
                                 unset.

Sign-up limits. Three limits count the sign-ups recorded so far:
* 5 from this IP in the last hour (config.SIGNUPS_PER_IP_PER_HOUR, the spec's limit);
* 30 from all IPs together in the last hour (SIGNUPS_ALL_PER_HOUR);
* 50 from all IPs together in the last 24 hours (SIGNUPS_ALL_PER_DAY).
A sign-up that finds one of them reached gets 429 rate_limited; it is not recorded and changes
nothing. Any other sign-up, once sign-up is open at all (see POST /subscribe), is recorded once,
whatever the address: new, unconfirmed or confirmed, or, while email goes only to the test inbox,
any other address, which is then refused. It counts until it is more than an hour old (more than 24
hours old for the daily limit). An accepted sign-up sends at most one email: a confirmation email,
or for a confirmed address the "already signed up" notice. So at most 50 sign-up emails, both kinds
together, go out in any 24 hours. One address gets a second one an hour after the first and then at
most one a day, with three exceptions: after a confirmation email whose send ended in an error, the
next sign-up may send a new link at once; the count starts again when the person confirms; and an
address that unsubscribed starts again as a new one. The limits are checked before the
address is looked up, and their counts move the same way for every address, so no answer, to this
sign-up or to a later one, tells whether an address is signed up. The per-IP limit trusts the first
X-Forwarded-For hop, which a direct caller can forge; the limits for all IPs together hold whatever
the header says. They keep sign-up emails well inside Resend's free tier (100 emails a day), which
the alert emails share, at a cost: a flood of sign-ups also turns real people away, for up to a
day. The last check of the limits, recording a sign-up, and looking up and storing it (for a
confirmed address: checking its wait and noting the time of a notice) happen under one lock
(_signup_lock), so sign-ups that arrive together can neither all pass a limit nor all send one
address an email. Confirming a sign-up (POST /confirm) takes the same lock, so an address cannot be
confirmed between a sign-up's look-up and its write. The web service runs as a single process,
which that lock covers. A sign-up already over a limit is refused without waiting for the lock.
Every accepted sign-up also runs the same number of database statements whatever the address, so
its answer takes about as long.
An address here is an inbox: letter case, surrounding spaces, a tag (name+news@example.org) and, at
Gmail, dots make no difference (crypto.normalize_email). Each email goes to the spelling that will
get the alerts: a confirmation to the address as just typed (stored in place of an unconfirmed
sign-up's earlier spelling, so the alerts go where the newest link went), a notice to the confirmed
address as stored, never to the spelling that was typed.

Privacy: the address is stored only encrypted and hashed. The IP is stored only as a peppered
hash, blanked once it is over an hour old (at the next sign-up recorded after that, or by the
hourly job, whichever comes first); the time of each sign-up, with no IP and no address, is kept
for a day for the daily limit, then deleted the same way. A sign-up still unconfirmed 7 days after
its last confirmation email (config.UNCONFIRMED_KEEP_DAYS) is deleted by the next accepted sign-up
or the hourly job, whichever comes first. A sign-up can neither change a confirmed subscription's
choices nor show them to whoever is signing up: the only thing it changes there is the time of a
notice (updated_at), and the notice, which lists the stored ZIP codes, goes to that address
alone. Full addresses are never logged (only masked, like n***@g***.com); a log line may say which
kind of sign-up email went out, so Render's logs, which are private, can show that a masked
address is already confirmed. The confirm and unsubscribe pages send no Referer, so their tokens
cannot leak to other sites, and uvicorn's access log (one line per request, query string
included) shows token=*** instead of a token: a filter on the "uvicorn.access" logger blanks it
out before the line is written.
"""
from __future__ import annotations

import hmac
import json
import logging
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from html import escape
from typing import Any, Iterator, NamedTuple, Optional

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from . import config as C
from . import crypto, db, email_render, emailer

router = APIRouter(prefix="/api/alerts", tags=["alerts"])

SUCCESS = {"ok": True, "status": "check_email"}
# A sign-up body is well under 1 KiB. Anything bigger is refused before it is read in full, so a
# flood of huge bodies cannot use up the web service's 512 MB.
MAX_BODY_BYTES = 16 * 1024
EMAIL_MAX_LEN = 254
# How long an address waits for its next sign-up email: a confirmation email, or for a confirmed
# address the "already signed up" notice. An hour for the second one, so that someone who lost the
# first can ask again, then a day for each later one, so that nobody can fill another person's inbox
# through the form. The wait counts from the row's updated_at: for an unconfirmed row, the time of
# its last confirmation email; for a confirmed row, the time it was confirmed or got its last notice.
# A sign-up sooner than that sends nothing; for an unconfirmed address it still saves the
# preferences, and the link already sent keeps working. An email whose send ended in an error does
# not count (send_signup_email lifts the wait).
CONFIRM_RESEND_COOLDOWN_S = 3600
LATER_RESEND_COOLDOWN_S = 24 * 3600
# The sign-up limits (see "Sign-up limits" in the module docstring). They count the recorded
# sign-ups, one each whatever the address: the accepted ones and, while email goes only to the test
# inbox, the ones refused for any other address. A sign-up refused by a limit, or while sign-up is
# closed to everyone (signups_closed), is not recorded. Each recorded sign-up sends at most one
# email (a confirmation email or a notice), so SIGNUPS_ALL_PER_DAY is also the most sign-up emails
# that can go out in any 24 hours. On top of these, config.SIGNUPS_PER_IP_PER_HOUR (5, the spec's
# limit) counts one IP, and a forged X-Forwarded-For gets around it; these two count all IPs
# together, whatever the header says.
SIGNUPS_ALL_PER_HOUR = 30      # recorded sign-ups from all IPs together in the last hour
SIGNUPS_ALL_PER_DAY = 50       # recorded sign-ups from all IPs together in the last 24 hours
# How far back the limits count. db.py keeps each IP hash for db.SIGNUP_HASH_KEEP_S and each
# sign-up time for db.SIGNUP_ROW_KEEP_S, no less than these (a test checks).
HOUR_S = 3600                  # the per-IP and the hourly limits
DAY_S = 24 * HOUR_S            # the daily limit
ADMIN_MAX_LIMIT = 500
# The address syntax browsers accept for <input type="email"> (WHATWG HTML), with a dot required
# in the domain.
EMAIL_RE = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                      r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+")
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{16,128}")
EVENT_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,80}")


# ── Shared plumbing ──────────────────────────────────────────────────────────
_ready: set[str] = set()            # databases whose tables exist (init() once per process each)
_ready_lock = threading.Lock()
# One sign-up at a time: the last check of the limits, recording the sign-up, and looking up and
# storing it (for a confirmed address: checking its wait and noting the time of a notice) happen
# under this lock, and so does send_signup_email's lifting of a cooldown. Without it, sign-ups
# arriving together could all pass a limit before any of them is recorded, or all find an
# address's wait over and each send it an email (a link, or a notice); and a cooldown lifted
# while a repeat sign-up for the address is saving its choices would be put back when that
# sign-up writes back the time of the last confirmation email. POST /confirm takes it too: a press
# of the confirm button between a sign-up's look-up of an unconfirmed address and its write would
# have that sign-up's choices written over a subscription confirmed a moment before, unseen (the
# thank-you page would show the choices from before). The web service runs as one process
# (render.yaml), so a lock in memory covers every sign-up; several processes would need a lock in
# the database. A sign-up already over a limit is refused before it would wait for the lock.
_signup_lock = threading.Lock()


@contextmanager
def _database() -> Iterator[db.DB]:
    """One connection for one request, closed afterwards."""
    database = db.connect()
    try:
        if database.ident not in _ready:
            with _ready_lock:
                if database.ident not in _ready:
                    database.init()
                    _ready.add(database.ident)
        yield database
    finally:
        database.close()


@lru_cache(maxsize=1)
def zip_index() -> dict:
    """The Dallas County ZIP codes, from alerts/static/zip_index.json (read once)."""
    with open(C.STATIC / "zip_index.json", encoding="utf-8") as f:
        return json.load(f)["zips"]


def client_ip(request: Request) -> str:
    """The first X-Forwarded-For hop (set by the Vercel rewrite and Render's proxy), else the
    socket peer. It is what the per-IP limit (config.SIGNUPS_PER_IP_PER_HOUR, 5 an hour) counts.
    A direct caller can forge the header and so get around that limit, but not around the limits
    for all IPs together (SIGNUPS_ALL_PER_HOUR, 30 an hour, and SIGNUPS_ALL_PER_DAY, 50 in 24
    hours), which count every recorded sign-up whatever the header says: even with a forged header,
    at most 50 sign-up emails (confirmations and notices together) go out in 24 hours."""
    first = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if first:
        return first[:64]
    return request.client.host if request.client else "unknown"


def _error(status: int, code: str, headers: Optional[dict] = None) -> JSONResponse:
    return JSONResponse({"detail": code}, status_code=status, headers=headers)


def _log(message: str) -> None:
    """One line in the service log (the backend logs with print). Never pass a full address."""
    print(f"[alerts] {message}", flush=True)


# ── Tokens in the access log ─────────────────────────────────────────────────
ACCESS_LOGGER = "uvicorn.access"


class _AccessLogTokenFilter(logging.Filter):
    """Keeps confirm and unsubscribe tokens out of uvicorn's access log.

    uvicorn logs every request on the "uvicorn.access" logger, query string included, as
    '%s - "%s %s HTTP/%s" %d' with the arguments (client address, method, path with query, HTTP
    version, status code). When that path holds "token=", this filter puts
    emailer.redact_tokens(path) in its place, so the line shows token=***. A record of any other
    shape is left as it is, and no line is ever dropped: filter() always returns True."""

    redacts_alerts_tokens = True        # how install_access_log_filter() finds it, even after a reload

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str) and "token=" in args[2]:
            record.args = (args[0], args[1], emailer.redact_tokens(args[2]), args[3], args[4])
        return True


def install_access_log_filter() -> None:
    """Attach the token filter to the "uvicorn.access" logger, once: a second call, or a reload of
    this module, finds the filter already there and adds nothing. The order against uvicorn's own
    logging setup does not matter: that setup replaces the logger's handlers but keeps its filters."""
    access_log = logging.getLogger(ACCESS_LOGGER)
    if not any(getattr(f, "redacts_alerts_tokens", False) for f in access_log.filters):
        access_log.addFilter(_AccessLogTokenFilter())


install_access_log_filter()


# ── Sign-up ──────────────────────────────────────────────────────────────────
class _Invalid(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def valid_email(email: str) -> bool:
    return 3 <= len(email) <= EMAIL_MAX_LEN and EMAIL_RE.fullmatch(email) is not None


def _clean_zips(value: Any) -> list[dict]:
    """1 to 3 distinct known ZIPs, each {"zip", "label"}; raises _Invalid("invalid_zips")."""
    if not isinstance(value, list) or not 1 <= len(value) <= C.MAX_ZIPS:
        raise _Invalid("invalid_zips")
    known = zip_index()
    out, seen = [], set()
    for item in value:
        zip_code, label = (item.get("zip"), item.get("label")) if isinstance(item, dict) else (item, None)
        if isinstance(zip_code, int) and not isinstance(zip_code, bool):
            zip_code = str(zip_code)
        if label == "":
            label = None
        if (not isinstance(zip_code, str) or zip_code.strip() not in known or zip_code.strip() in seen
                or (label is not None and label not in C.ZIP_LABELS)):
            raise _Invalid("invalid_zips")
        seen.add(zip_code.strip())
        out.append({"zip": zip_code.strip(), "label": label})
    return out


def validate_signup(body: dict) -> dict:
    """The sign-up fields, cleaned and with defaults; raises _Invalid(code) at the first bad field
    (checked in this order: email, zips, language, level, is_adult)."""
    email = body.get("email")
    if not isinstance(email, str) or not valid_email(email.strip()):
        raise _Invalid("invalid_email")
    zips = _clean_zips(body.get("zips"))
    language = body.get("language")
    language = "both" if language in (None, "") else language
    if language not in C.LANGUAGE_CHOICES:
        raise _Invalid("invalid_language")
    level = body.get("level")
    level = "sensitive" if level in (None, "") else level
    if level not in C.LEVEL_CHOICES:
        raise _Invalid("invalid_level")
    if body.get("is_adult") is not True:
        raise _Invalid("must_be_adult")
    return {"email": email.strip(), "zips": zips, "language": language, "level": level}


def _honeypot_filled(value: Any) -> bool:
    return bool(value.strip()) if isinstance(value, str) else bool(value)


class _TooLarge(Exception):
    pass


async def _json_body(request: Request) -> Any:
    """The parsed JSON body. Raises _TooLarge once it passes MAX_BODY_BYTES (the rest is never
    read), and ValueError or RecursionError (very deep nesting) when it is not JSON."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise _TooLarge()
    body = bytearray()
    async for chunk in request.stream():         # also covers chunked bodies with no length
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise _TooLarge()
    return json.loads(bytes(body))


@router.post("/subscribe")
async def subscribe(request: Request, background: BackgroundTasks):
    try:
        body = await _json_body(request)
    except _TooLarge:
        return _error(413, "invalid_request")
    except (ValueError, RecursionError):          # includes UnicodeDecodeError
        return _error(400, "invalid_request")
    if not isinstance(body, dict):
        return _error(400, "invalid_request")
    if _honeypot_filled(body.get("website")):
        return JSONResponse(SUCCESS)            # a bot: same answer, nothing stored or sent
    try:
        fields = validate_signup(body)
    except _Invalid as exc:
        return _error(400, exc.code)
    if not crypto.configured() or signups_closed():
        return _error(503, "not_configured")
    return await run_in_threadpool(_subscribe, fields, client_ip(request), background)


def signups_closed() -> bool:
    """True while no sign-up email can go out to any address: dry run is on, Resend is not set up,
    or email goes only to the test inbox and ALERTS_TEST_INBOX is not set (emailer.sending_on).
    Every valid sign-up then gets 503 not_configured at once, which the Alerts tab shows as
    "Sign-up is not open yet": the same answer for every address, and nothing is stored, recorded
    or sent."""
    return not emailer.sending_on()


def signups_open(email: str) -> bool:
    """Whether a sign-up for this address is taken: only when its confirmation email would really
    go out (emailer.delivers_to: dry run off, Resend set up, and email going to every subscriber or
    this address being ALERTS_TEST_INBOX). Otherwise the answer is 503 not_configured ("Sign-up is
    not open yet"), and nothing is stored or sent: the usual answer would tell the person to look
    for an email that will not come. While email goes only to the test inbox, that answer tells
    whether an address is the test inbox, which is the authors' own, so _subscribe asks this only
    after the sign-up limits, and records the sign-up first: each such answer counts toward the
    limits, as an accepted sign-up does (at most 5 an hour from one IP, 50 a day from all IPs)."""
    return emailer.delivers_to(email)


def _subscribe(fields: dict, ip: str, background: BackgroundTasks) -> JSONResponse:
    """Rate limit, record and store the sign-up, then queue the one email it may send (see
    _store_subscription), to go out after the answer so that a known address cannot be told from
    a new one by how long the answer takes. The answer is the same for a new, an unconfirmed and a
    confirmed address, whether or not an email is due. While email goes only to the test inbox, a
    sign-up for any other address is refused (503 not_configured) once it is recorded, before
    anything is stored (see signups_open).

    The limits are checked twice. First without the lock: a refusal then is already right (the
    counts hold only recorded sign-ups), so once a flood has reached a limit, its sign-ups are
    refused without queuing for the lock, where each would hold one of the threads the rest of the
    backend shares. Then under the lock, where the check, the record and the storing (for a
    confirmed address: the check of its wait and the time of a notice) are one step. The limits,
    the wait between sign-up emails and the 7-day expiry are all judged at one time, `now`, read
    once the lock is held."""
    try:
        ip_digest = crypto.ip_hash(ip)
        email_digest = crypto.email_hash(fields["email"])
        with _database() as database:
            if _rate_limited(database, ip_digest, int(time.time())):
                return _error(429, "rate_limited")          # not recorded: a refused try does not count
            with _signup_lock:
                now = int(time.time())
                if _rate_limited(database, ip_digest, now):     # a sign-up recorded meanwhile can fill a limit
                    return _error(429, "rate_limited")
                database.add_signup_attempt(ip_digest, now)     # once per sign-up within the limits
                if not signups_open(fields["email"]):            # recorded first: see signups_open
                    return _error(503, "not_configured")
                database.prune_unconfirmed(C.UNCONFIRMED_KEEP_DAYS, now=_utc(now))
                due = _store_subscription(database, fields, email_digest, now)
    except crypto.NotConfigured:
        return _error(503, "not_configured")
    if due is not None:
        background.add_task(send_signup_email, fields["email"], due)
    return JSONResponse(SUCCESS)


def _rate_limited(database: db.DB, ip_digest: str, now: int) -> bool:
    """True when a sign-up at `now` (UNIX seconds) must be refused: this IP already has
    config.SIGNUPS_PER_IP_PER_HOUR recorded sign-ups in the last hour, all IPs together have
    SIGNUPS_ALL_PER_HOUR in the last hour, or all IPs together have SIGNUPS_ALL_PER_DAY in the last
    24 hours. Every recorded sign-up counts once, whatever its address, and this runs before the
    address is looked up, so a refusal, and every count it reads, is the same for a new, an
    unconfirmed and a confirmed address."""
    if database.count_signup_attempts(ip_digest, now - HOUR_S) >= C.SIGNUPS_PER_IP_PER_HOUR:
        return True
    if database.count_all_signup_attempts(now - HOUR_S) >= SIGNUPS_ALL_PER_HOUR:
        return True
    return database.count_all_signup_attempts(now - DAY_S) >= SIGNUPS_ALL_PER_DAY


class SignupEmail(NamedTuple):
    """The one email a sign-up may send: decided under the lock, sent after the answer.

    kind: "confirmation" (for a new or an unconfirmed address) or "notice" (the "already signed
    up" notice, for a confirmed address). language and zips: what the email shows. For a
    confirmation they are the choices the sign-up just saved; for a notice, the subscription's
    stored ones, never what the sign-up asked for. unsubscribe_token: the subscription's own, for
    the List-Unsubscribe headers and a notice's link (email_render.one_click_url_for).
    confirm_token: the new link's, for a confirmation only. to_enc: for a notice, the stored address
    (encrypted), where the notice goes instead of the address as typed, which can be another
    spelling of it; None for a confirmation, which goes to the address as typed (and stored)."""

    kind: str
    language: str
    zips: list
    unsubscribe_token: str
    confirm_token: Optional[str] = None
    to_enc: Optional[str] = None


def _store_subscription(database: db.DB, fields: dict, email_digest: str,
                        now: int) -> Optional[SignupEmail]:
    """Store a sign-up and say which email it should send: a SignupEmail, or None for no email.
    `now` is UNIX seconds. The wait between two sign-up emails to an address (_resend_cooling_down:
    an hour, later a day) counts from its row's updated_at: the time of its last confirmation email,
    or for a confirmed row the time it was confirmed or got its last notice.

    * A new address: a new unconfirmed row with the sign-up's choices, and a confirmation email.
    * An unconfirmed address: the sign-up's choices replace the stored ones. If the address's wait
      is over, it also gets a new confirm token (the old link stops working), the address as typed
      replaces the stored spelling, and a confirmation email with the new link goes to it, so
      whoever confirms gets the alerts at the address the link went to. If not, the confirm token,
      the stored spelling and the time of the last email stay as they are (the link already sent
      keeps working), and no email goes out.
    * A confirmed address: nothing the sign-up asked for is stored. Its ZIP codes and labels,
      language, level, is_adult, tokens, confirmed flag and confirmed_at stay as they are, so
      someone who knows the address still cannot change or stop its alerts. If its wait is over
      (updated_at: the time it was confirmed, or of its last notice), updated_at becomes now and
      the "already signed up" notice goes out to the stored address, with the stored choices in
      the stored language. If not, nothing changes and no email goes out; updated_at is written back
      as it was, only so that this sign-up runs as many database statements as any other.

    Each case runs one write (an insert or an update), so the answer takes about as long whatever
    the address. The caller holds _signup_lock, so two sign-ups for one address cannot both find
    its wait over, and POST /confirm, which takes the lock too, cannot confirm the address between
    the look-up and the write."""
    prefs = {"zips": fields["zips"], "language": fields["language"], "level": fields["level"],
             "is_adult": True}
    former_digest = crypto.former_email_hash(fields["email"])
    for _ in range(2):                  # a second pass only if the same address was added meanwhile
        # Both look-ups for every address, so that each sign-up does the same database work. A row
        # found only by the former hash gets today's with whatever else is written.
        known, stored_before = [database.get_subscription_by_hash(h) for h in (email_digest, former_digest)]
        existing = known or stored_before
        rehash = {} if known else {"email_hash": email_digest}
        if existing is None:
            confirm_token, unsubscribe_token = crypto.new_token(), crypto.new_token()
            new_id = database.add_subscription({
                **prefs, "email_enc": crypto.encrypt_email(fields["email"]), "email_hash": email_digest,
                "confirmed": False, "confirm_token": confirm_token, "unsubscribe_token": unsubscribe_token})
            if new_id is not None:
                return SignupEmail("confirmation", fields["language"], fields["zips"], unsubscribe_token,
                                   confirm_token)
            continue
        if existing["confirmed"]:
            if _resend_cooling_down(existing["updated_at"], now, since=existing["confirmed_at"]):
                # Its wait is not over: nothing changes and nothing is sent. Writing updated_at back
                # as it was keeps this sign-up's database work (one write) and so its answer time
                # the same as for any other address.
                database.update_subscription(existing["id"], {**rehash, "updated_at": existing["updated_at"]})
                return None
            database.update_subscription(existing["id"], rehash)     # sets updated_at: the notice's time
            return SignupEmail("notice", existing["language"], existing["zips"], existing["unsubscribe_token"],
                               to_enc=existing["email_enc"])
        if _resend_cooling_down(existing["updated_at"], now, since=existing["created_at"]):
            # The confirm token stays, so the link already sent keeps working. So does updated_at
            # (when that email went out): the resend cooldown and the 7-day expiry count from it.
            database.update_subscription(existing["id"], {**prefs, **rehash, "updated_at": existing["updated_at"]})
            return None
        confirm_token = crypto.new_token()           # the old confirm link stops working
        # The new link goes to the address as typed now; storing that spelling sends the alerts there too.
        changes = {**prefs, **rehash, "confirm_token": confirm_token, "email_enc": crypto.encrypt_email(fields["email"])}
        if (_unix_seconds(existing["updated_at"]) or 0) < (_unix_seconds(existing["created_at"]) or 0):
            # The wait was lifted because the first email failed: this one is the first that goes out,
            # so the next can follow after an hour.
            changes["created_at"] = db.now_iso()
        database.update_subscription(existing["id"], changes)
        return SignupEmail("confirmation", fields["language"], fields["zips"], existing["unsubscribe_token"],
                           confirm_token)
    return None


def _resend_cooling_down(last_email_at: Any, now: int, since: Any = None) -> bool:
    """True if a sign-up at `now` (UNIX seconds) is too soon for another sign-up email.

    `last_email_at` is the row's updated_at (ISO-8601 UTC text): for an unconfirmed row the time of
    its last confirmation email, for a confirmed row the time it was confirmed or got its last
    notice. `since` is when that began: the row's created_at or confirmed_at. While the two are the
    same time, there has been no second email, and the wait is CONFIRM_RESEND_COOLDOWN_S; once the
    last email is later, it is LATER_RESEND_COOLDOWN_S. The same rule holds back a new confirmation
    link and an "already signed up" notice. A time that cannot be read counts as long ago, so the
    person can still get an email."""
    sent_at, began = _unix_seconds(last_email_at), _unix_seconds(since)
    if sent_at is None:
        return False
    first = began is None or sent_at - began < CONFIRM_RESEND_COOLDOWN_S
    return now - sent_at < (CONFIRM_RESEND_COOLDOWN_S if first else LATER_RESEND_COOLDOWN_S)


def _unix_seconds(value: Any) -> Optional[int]:
    """UNIX seconds for a stored time such as "2026-12-21T04:07:31Z" (a time without a zone is
    taken as UTC), or None if it cannot be read."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp())


def _utc(unix_seconds: float) -> datetime:
    """UNIX seconds as a timezone-aware UTC datetime."""
    return datetime.fromtimestamp(unix_seconds, tz=timezone.utc)


# What the log line calls each kind of sign-up email.
EMAIL_KIND_NAMES = {"confirmation": "confirmation email", "notice": "already-signed-up notice"}


def send_signup_email(email: str, due: SignupEmail) -> dict:
    """Render and send (or, in dry run, print) the email a sign-up queued: the confirmation email
    or the "already signed up" notice, as `due` says. Runs after the answer. Never raises.

    `email` is the address as typed. A confirmation goes there; a notice goes to the stored address
    (due.to_enc, decrypted here, after the answer).

    emailer.send applies dry run and the test-inbox rule. Unless dry run already printed the email,
    one log line gives its kind, the masked address (n***@g***.com) and the outcome.

    If the email could not go out (emailer.send answered status "error", or rendering or sending
    raised), the resend cooldown is lifted (_lift_resend_cooldown), so the next sign-up for this
    address sends it at once instead of an hour or a day later: a new link, or the notice, which is how
    a subscriber who has had no alert yet finds the unsubscribe link. Each such retry is still an
    accepted sign-up, counted by the limits like any other. Status "dry_run" and
    "blocked_not_test_inbox" are what the settings ask for, not failures, so they keep the
    cooldown. (Rarely, a send that ended in an error went out anyway, for example when the network
    failed after Resend took the email; then a second one can arrive within the hour.)"""
    to = email
    try:
        if due.to_enc:
            to = crypto.decrypt_email(due.to_enc)
        one_click_url = email_render.one_click_url_for(due.unsubscribe_token)
        if due.kind == "confirmation":
            subject, html, text, headers = email_render.confirmation_email(
                due.language, due.zips, email_render.confirm_url_for(due.confirm_token), one_click_url)
        elif due.kind == "notice":
            subject, html, text, headers = email_render.already_signed_up_email(
                due.language, due.zips, one_click_url)
        else:
            raise ValueError("unknown kind of sign-up email")
        result = emailer.send(to, subject, html, text, headers)
    except Exception as exc:                        # a failed email must not fail anything else
        result = {"status": "error", "id": None, "error": type(exc).__name__}
    status = result.get("status")
    note = ""
    if status == "error":
        note = f"; {_lift_resend_cooldown(due)}"
    if status != "dry_run":                         # dry run already printed its own summary
        detail = f" ({result['error']})" if result.get("error") else ""
        kind = EMAIL_KIND_NAMES.get(due.kind, "sign-up email")
        _log(f"{kind} to {emailer.mask_email(to)}: {status}{detail}{note}")
    return result


def _lift_resend_cooldown(due: SignupEmail) -> str:
    """After a sign-up email failed: set the time of the address's last one (its row's updated_at) to
    LATER_RESEND_COOLDOWN_S (the longer wait) before now, so the next sign-up for the address finds
    the cooldown over. db.lift_signup_wait changes the row only while it is as `due` left it: for a
    confirmation email unconfirmed and with the same link (a newer link, and a subscription confirmed
    meanwhile, are never touched), for a notice confirmed. Runs after the answer, on its own short
    database connection. Never raises; returns a few words for the log line, never any part of the
    address."""
    try:
        earlier = _utc(time.time() - LATER_RESEND_COOLDOWN_S)
        with _database() as database, _signup_lock:
            lifted = database.lift_signup_wait(due.unsubscribe_token, due.confirm_token, earlier)
    except Exception as exc:                        # a log line, never an error for anyone
        return f"resend cooldown not lifted ({type(exc).__name__})"
    return "resend cooldown lifted" if lifted else "resend cooldown not lifted (the sign-up has changed since)"


# ── Confirm and unsubscribe ──────────────────────────────────────────────────
PAGES = {
    "confirm_ask": (200, {
        "en": ("Turn on your air alerts?",
               "Press the button to start getting air alerts by email. Didn't sign up? Close this page: "
               "we delete the sign-up after 7 days.", None),
        "es": ("¿Activar sus alertas del aire?",
               "Presione el botón para empezar a recibir alertas del aire por correo. ¿No se inscribió? "
               "Cierre esta página: borramos la inscripción después de 7 días.", None),
    }),
    "confirmed": (200, {
        "en": ("Your air alerts are on",
               "Thank you for confirming. We will email you when the air near your ZIP codes may turn "
               "unhealthy or a sensor already shows it, and again when it improves.",
               "Your ZIP codes:"),
        "es": ("Sus alertas del aire están activadas",
               "Gracias por confirmar. Le enviaremos un correo cuando el aire cerca de sus códigos postales "
               "pueda volverse insalubre o un sensor ya lo muestre, y otra vez cuando mejore.",
               "Sus códigos postales:"),
    }),
    # For the level "everyone": only a sensor's reading starts a red alert, never a forecast.
    "confirmed_everyone": (200, {
        "en": ("Your air alerts are on",
               "Thank you for confirming. We will email you when a sensor near your ZIP codes shows red air "
               "(Unhealthy) or worse, and again when it improves.",
               "Your ZIP codes:"),
        "es": ("Sus alertas del aire están activadas",
               "Gracias por confirmar. Le enviaremos un correo cuando un sensor cerca de sus códigos postales "
               "muestre aire en nivel rojo (Insalubre) o peor, y otra vez cuando mejore.",
               "Sus códigos postales:"),
    }),
    "invalid": (404, {
        "en": ("This link is not valid",
               "This link no longer works, or it was not copied in full. If you signed up more than "
               "once, use the link in the newest email. Sign-ups that are never confirmed are deleted "
               "after 7 days; then please sign up again.", None),
        "es": ("Este enlace no es válido",
               "Este enlace ya no funciona, o no se copió completo. Si se inscribió más de una vez, use "
               "el enlace del correo más reciente. Las inscripciones que no se confirman se borran "
               "después de 7 días; en ese caso, inscríbase de nuevo.", None),
    }),
    "unsubscribed": (200, {
        "en": ("You are unsubscribed",
               "You are unsubscribed and your information is deleted. You will not get any more emails "
               "from Shared Skies Alerts.", None),
        "es": ("Su suscripción está cancelada",
               "Su suscripción está cancelada y su información se borró. No recibirá más correos de "
               "Shared Skies Alerts.", None),
    }),
    # No subscription has the token: already unsubscribed, or an email from an earlier sign-up.
    "unsubscribe_unknown": (200, {
        "en": ("This link is no longer in use",
               "If you already unsubscribed, you are done: your information is deleted. If you still get "
               "air alerts, use the Unsubscribe link in the newest one.", None),
        "es": ("Este enlace ya no está en uso",
               "Si ya canceló su suscripción, no tiene que hacer nada más: su información se borró. Si "
               "todavía recibe alertas del aire, use el enlace para cancelar la suscripción de la más "
               "reciente.", None),
    }),
    "unsubscribe_ask": (200, {
        "en": ("Unsubscribe from Shared Skies Alerts?",
               "Press the button to stop your air alerts. Your email address and ZIP codes will be "
               "deleted.", None),
        "es": ("¿Cancelar su suscripción a Shared Skies Alerts?",
               "Presione el botón para dejar de recibir las alertas del aire. Su correo electrónico y "
               "sus códigos postales se borrarán.", None),
    }),
}
PAGE_LINK = {"en": "Go to Shared Skies Alerts", "es": "Ir a Shared Skies Alerts"}
# The pages with a button, which POSTs to the page's own address.
PAGE_BUTTONS = {
    "confirm_ask": {"en": "Confirm my alerts", "es": "Confirmar mis alertas"},
    "unsubscribe_ask": {"en": "Unsubscribe", "es": "Cancelar la suscripción"},
}
PAGE_STYLE = (
    "body{margin:0;background:#050810;color:#f1f5f9;"
    "font:16px/1.6 system-ui,-apple-system,'Segoe UI',Roboto,Arial,sans-serif}"
    "main{max-width:560px;margin:0 auto;padding:48px 20px}"
    ".brand{color:#38bdf8;font-weight:700;letter-spacing:.02em;margin:0 0 24px}"
    "section{background:#0f172a;border:1px solid rgba(148,163,184,.16);border-radius:14px;"
    "padding:24px;margin:0 0 16px}"
    "h1{font-size:22px;line-height:1.3;margin:0 0 12px;color:#fff}"
    "p{margin:0 0 12px;color:rgba(226,232,240,.85)}"
    "a.button{display:inline-block;margin-top:4px;background:#38bdf8;color:#050810;font-weight:700;"
    "text-decoration:none;padding:10px 18px;border-radius:999px}"
    "a.button:focus-visible{outline:3px solid #fbbf24;outline-offset:2px}"
    "form{margin:0}"
    "button.button{margin-top:4px;background:#38bdf8;color:#050810;font:inherit;font-weight:700;"
    "border:0;cursor:pointer;padding:10px 18px;border-radius:999px}"
    "button.button:focus-visible{outline:3px solid #fbbf24;outline-offset:2px}"
)


def _zip_list_text(zips: list, lang: str) -> str:
    items = []
    for z in zips or []:
        label = z.get("label") if isinstance(z, dict) else None
        code = z.get("zip") if isinstance(z, dict) else z
        if label:
            label = email_render.ZIP_LABELS_ES.get(label, label) if lang == "es" else label
            items.append(f"{code} ({label})")
        else:
            items.append(str(code))
    return ", ".join(items)


def page(name: str, zips: Optional[list] = None) -> HTMLResponse:
    """A small self-contained page in English and Spanish, dark like the site, linking back to the
    Alerts tab. No Referer is sent from it, so the token in its URL stays private.

    A page of PAGE_BUTTONS has in each language, instead of the link, a form with one button that
    POSTs to the page's own address, query string and token included (a form with no action
    attribute submits to its page's URL). On "confirm_ask" a script presses it as soon as the page
    opens, so a person who has pressed the button in the email does not have to press a second one;
    without JavaScript the button is there."""
    status, texts = PAGES[name]
    sections = []
    for lang in ("en", "es"):
        title, body, zips_label = texts[lang]
        zip_line = ""
        if zips_label and zips:
            zip_line = f"<p>{escape(zips_label)} {escape(_zip_list_text(zips, lang))}</p>"
        if name in PAGE_BUTTONS:
            action = (f'<form method="post"><button class="button" type="submit">'
                      f"{escape(PAGE_BUTTONS[name][lang])}</button></form>")
        else:
            home = escape(email_render.alerts_tab_url(language=lang))
            action = f'<a class="button" href="{home}">{escape(PAGE_LINK[lang])}</a>'
        sections.append(f'<section lang="{lang}"><h1>{escape(title)}</h1><p>{escape(body)}</p>{zip_line}'
                        f"{action}</section>")
    html = ("<!DOCTYPE html>"
            '<html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="robots" content="noindex"><meta name="referrer" content="no-referrer">'
            f"<title>{escape(texts['en'][0])} | Shared Skies Alerts</title>"
            f"<style>{PAGE_STYLE}</style></head>"
            f'<body><main><p class="brand">Shared Skies Alerts</p>{"".join(sections)}</main>'
            f'{"<script>document.forms[0].submit()</script>" if name == "confirm_ask" else ""}</body></html>')
    return HTMLResponse(html, status_code=status,
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


def _valid_token(token: str) -> bool:
    return isinstance(token, str) and TOKEN_RE.fullmatch(token) is not None


@router.get("/confirm", response_class=HTMLResponse)
def confirm_page(token: str = ""):
    # (A comment, not a docstring: FastAPI would publish a docstring in the API's /docs page.)
    # The link in the confirmation email. A GET confirms nothing: anti-spam software often opens the
    # links in an email on its own, and that would sign up whoever's address someone typed into the
    # form. The page POSTs to confirm: in a browser at once, without JavaScript by its button. A
    # sign-up confirmed before gets the page that says so, without its ZIP codes: the link may be in
    # a forwarded email or a browser's history.
    row = None
    if _valid_token(token):
        with _database() as database:
            row = database.get_subscription_by_confirm_token(token)
    if row is None:
        return page("invalid")
    return page(_confirmed_page(row) if row["confirmed"] else "confirm_ask")


@router.post("/confirm", response_class=HTMLResponse)
def confirm(token: str = ""):
    # Under _signup_lock, so a sign-up for the same address that is storing its choices finishes
    # first: a confirmed subscription never has a sign-up's choices written over it afterwards. If
    # that sign-up sent a new link, this older one then shows the "link not valid" page.
    row = None
    if _valid_token(token):
        with _database() as database, _signup_lock:
            row = database.confirm_subscription(token)
    if row is None:
        return page("invalid")
    # The ZIP codes are listed only by the press that confirms, not by a second one.
    return page(_confirmed_page(row), zips=row.get("zips") if row.get("newly_confirmed") else None)


def _confirmed_page(row: dict) -> str:
    return "confirmed_everyone" if row.get("level") == "everyone" else "confirmed"


def _unsubscribe(token: str) -> bool:
    """Delete the subscription with this token. False if there is none: it was deleted before, or the
    link is from before the person unsubscribed and signed up again."""
    if not _valid_token(token):
        return False
    with _database() as database:
        return database.delete_subscription_by_token(token)


@router.get("/unsubscribe", response_class=HTMLResponse)
def unsubscribe_page(token: str = ""):
    return page("unsubscribed" if _unsubscribe(token) else "unsubscribe_unknown")


@router.post("/unsubscribe")
def unsubscribe_post(token: str = ""):
    _unsubscribe(token)
    return {"ok": True}


@router.get("/unsubscribe/one-click", response_class=HTMLResponse)
def one_click_page(token: str = ""):
    # The unsubscribe address in every email. A GET deletes nothing: anti-spam software often opens
    # the links in an email on its own (RFC 8058, section 1). The page's button POSTs.
    return page("unsubscribe_ask")


@router.post("/unsubscribe/one-click", response_class=HTMLResponse)
def one_click_unsubscribe(token: str = ""):
    # What a mail program sends (RFC 8058), and what the page's button sends: delete at once.
    return page("unsubscribed" if _unsubscribe(token) else "unsubscribe_unknown")


# ── Status ───────────────────────────────────────────────────────────────────
_status_cache: Optional[tuple[bytes, float]] = None     # (JSON body, expires_at on time.monotonic())


def clear_status_cache() -> None:
    global _status_cache
    _status_cache = None


@router.get("/status")
def status():
    global _status_cache
    cached, now = _status_cache, time.monotonic()
    if cached is not None and cached[1] > now:
        return Response(cached[0], media_type="application/json")
    try:
        with _database() as database:
            zips = database.alert_status_all()
    except Exception as exc:                        # database unreachable: stale beats nothing
        _log(f"status read failed: {type(exc).__name__}")
        if cached is not None:
            return Response(cached[0], media_type="application/json")
        return _error(503, "unavailable")
    updated = max((p["updated_at"] for p in zips.values() if p.get("updated_at")), default=None)
    body = json.dumps({"updated_at": updated, "zips": zips}, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")
    _status_cache = (body, now + C.STATUS_CACHE_S)
    return Response(body, media_type="application/json")


# ── Replay ───────────────────────────────────────────────────────────────────
def _replay_path(event_id: str):
    """The replay file for a valid id inside alerts/replay/, or None."""
    if not isinstance(event_id, str) or EVENT_ID_RE.fullmatch(event_id) is None:
        return None
    folder = C.REPLAY.resolve()
    path = (folder / f"{event_id}.json").resolve()
    if path.parent != folder or not path.is_file():
        return None
    return path


@router.get("/replay")
def replay_list():
    events = []
    folder = C.REPLAY
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        if _replay_path(path.stem) is None:
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict) and isinstance(doc.get("hours"), list):
            events.append({"event_id": path.stem, "title": doc.get("title"), "title_es": doc.get("title_es"),
                           "zip": doc.get("zip"), "onset_local": doc.get("onset_local")})
    return events


@router.get("/replay/{event_id}")
def replay_event(event_id: str):
    path = _replay_path(event_id)
    if path is None:
        return _error(404, "not_found")
    return FileResponse(path, media_type="application/json")


# ── Admin ────────────────────────────────────────────────────────────────────
def _admin_denied(request: Request) -> Optional[JSONResponse]:
    """None if the request carries "Authorization: Bearer <ADMIN_TOKEN>", else the error answer."""
    expected = C.env("ADMIN_TOKEN")
    if not expected:
        return _error(503, "not_configured")
    scheme, _, given = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(given.strip().encode("utf-8"),
                                                             expected.encode("utf-8")):
        return _error(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})
    return None


@router.get("/admin/messages")
def admin_messages(request: Request, limit: int = 50):
    denied = _admin_denied(request)
    if denied is not None:
        return denied
    with _database() as database:
        return {"messages": database.recent_messages(max(1, min(limit, ADMIN_MAX_LIMIT)))}


@router.get("/admin/summary")
def admin_summary(request: Request):
    denied = _admin_denied(request)
    if denied is not None:
        return denied
    with _database() as database:
        return database.summary()
