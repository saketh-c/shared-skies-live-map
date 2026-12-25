"""Sending email for Shared Skies Alerts, through Resend's REST API, with two safety rules.

1. Dry run. While ALERTS_DRY_RUN is on (the default), nothing is sent. A summary is printed
   instead: the recipient masked (n***@g***.com for name@gmail.com), the subject and the plain-text
   body. Everything after each "token=" in that printout, up to the next &, whitespace, #, quote
   or angle bracket, is replaced by ***, so a log can never be used to confirm or cancel someone
   else's alerts.
   In GitHub Actions (GITHUB_ACTIONS=true, which GitHub sets for every step) the printout says
   less, because this repository is public and so are its Actions logs, where the hourly job
   prints its alert emails. There the "to:" line never shows the recipient, not even masked: it
   reads "(not shown in GitHub Actions logs)". And an email the same as one this process already
   printed (the same subject and the same text once its tokens are hidden) is not printed again,
   so the printout shows neither who gets an alert nor how many people get the same one (the
   hourly job's own last line still gives the hour's email counts). Anywhere else every email is
   printed, with the recipient masked: the web service prints its confirmation emails to Render's
   logs, which are private.
2. Test inbox only. With dry run off, email goes only to ALERTS_TEST_INBOX, unless
   ALERTS_SEND_TO_SUBSCRIBERS is true (set only after the authors approve sending to subscribers).
   Any other address is refused without a request (status "blocked_not_test_inbox").

Otherwise `send` makes one POST to https://api.resend.com/emails with RESEND_API_KEY as a Bearer
token, from ALERTS_FROM_EMAIL. A 429 answer (rate limited, so nothing was sent) is retried twice
after a short wait, unless it says that the day's or the month's emails are used up. Nothing else is
retried here, so one call never sends an email twice. The API key and full
email addresses are never printed or logged, not even in error messages.
"""
from __future__ import annotations

import hashlib
import re
import time
from typing import Optional

import httpx

from . import config as C
from .crypto import normalize_email

RESEND_URL = "https://api.resend.com/emails"
TIMEOUT_S = 15.0
RETRIES_ON_429 = 2
MAX_WAIT_S = 5.0
USER_AGENT = "shared-skies-alerts/1.0"
HIDDEN_RECIPIENT = "(not shown in GitHub Actions logs)"

# A token's whole value: everything up to the next &, whitespace, #, quote or angle bracket, so a
# percent-escape or any other character cannot leave part of it showing.
_TOKEN_IN_URL = re.compile(r"(token=)[^&\s#\"'<>]+")
_ADDRESS = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
# In GitHub Actions: the SHA-256 digests (of subject, a line break and the token-hidden text) of
# the dry-run emails this process has printed, so the same email is printed once.
_printed: set[str] = set()


def mask_email(address: str) -> str:
    """'n***@g***.com' for 'name@gmail.com': enough to tell inboxes apart in a log, not to read them."""
    local, at, domain = (address or "").strip().rpartition("@")
    if not at or not local or not domain:
        return "***"
    host, dot, tld = domain.rpartition(".")
    if not dot or not host:
        return f"{local[0]}***@{domain[0]}***"
    return f"{local[0]}***@{host[0]}***.{tld}"


def redact_tokens(text: str) -> str:
    """The text with the whole value of every 'token=' in it (up to the next &, whitespace, #,
    quote or angle bracket) replaced by ***."""
    return _TOKEN_IN_URL.sub(r"\1***", text or "")


def in_github_actions() -> bool:
    """True in GitHub Actions, where GitHub sets GITHUB_ACTIONS=true. This repository is public,
    so its Actions logs are public too."""
    return C.env("GITHUB_ACTIONS").lower() == "true"


def forget_printed() -> None:
    """Forget which emails were printed in GitHub Actions, so the next one prints even if it is
    the same as an earlier one (for tests)."""
    _printed.clear()


def _result(status: str, provider_id: Optional[str] = None, error: Optional[str] = None) -> dict:
    return {"status": status, "id": provider_id, "error": error}


def _http_client() -> httpx.Client:
    """The HTTP client used for Resend. Tests replace this to use a mock transport."""
    return httpx.Client(timeout=TIMEOUT_S)


def _print_dry_run(to: str, subject: str, text: str) -> None:
    """Print the dry-run summary of one email (see the module docstring): tokens hidden, and in
    GitHub Actions the recipient hidden too and an email already printed left out."""
    text = redact_tokens(text)
    if in_github_actions():
        digest = hashlib.sha256(f"{subject}\n{text}".encode("utf-8")).hexdigest()
        if digest in _printed:
            return
        _printed.add(digest)
        recipient = HIDDEN_RECIPIENT
    else:
        recipient = mask_email(to)
    lines = ["[alerts] DRY RUN, email not sent (ALERTS_DRY_RUN is on)",
             f"  to:      {recipient}",
             f"  subject: {subject}",
             "  text:"]
    lines += ["    " + line for line in text.splitlines()]
    print("\n".join(lines), flush=True)


def _retry_after(response: httpx.Response) -> float:
    try:
        wait = float(response.headers.get("retry-after", "1"))
    except ValueError:
        wait = 1.0
    return min(MAX_WAIT_S, max(0.5, wait))


def _describe_error(response: httpx.Response) -> str:
    """'resend 422 validation_error: <message>', with any address in the message masked."""
    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    name = str(body.get("name") or "error")
    message = _ADDRESS.sub(lambda m: mask_email(m.group(0)), str(body.get("message") or ""))[:300]
    return f"resend {response.status_code} {name}" + (f": {message}" if message else "")


_ERROR_CODE = re.compile(r"(resend \d{3} \w+|network error: \w+|[A-Za-z_]+(?: [a-z]+)*)")


def error_code(error: Optional[str]) -> str:
    """The short, fixed part of a send's "error", for a public log: 'resend 429 daily_quota_exceeded',
    'network error ReadTimeout', 'not_configured'. Resend's own message, which can quote an address,
    is left out."""
    found = _ERROR_CODE.match(error or "")
    return found.group(1).replace(": ", " ") if found else "unknown error"


def _test_sender() -> bool:
    """Whether ALERTS_FROM_EMAIL is Resend's own test sender (onboarding@resend.dev), which delivers
    only to the Resend account's own address."""
    return "@resend.dev" in C.env("ALERTS_FROM_EMAIL").lower()


def sending_on() -> bool:
    """Whether send() can hand an email for some address to Resend now: dry run is off, Resend is
    set up (RESEND_API_KEY and ALERTS_FROM_EMAIL), and email goes either to every subscriber
    (ALERTS_SEND_TO_SUBSCRIBERS) or to a test inbox that is set (ALERTS_TEST_INBOX). Which
    addresses it may go to is delivers_to's question."""
    if C.dry_run() or not C.env("RESEND_API_KEY") or not C.env("ALERTS_FROM_EMAIL"):
        return False
    return C.send_to_subscribers() or bool(normalize_email(C.env("ALERTS_TEST_INBOX")))


def delivers_to(to: str) -> bool:
    """Whether send() would hand an email for this address to Resend now: sending is on
    (sending_on), and either email goes to every subscriber (ALERTS_SEND_TO_SUBSCRIBERS, from an
    address of our own, not Resend's test sender) or the address is ALERTS_TEST_INBOX. The sign-up
    API refuses a sign-up whose confirmation would not go out, so nobody is told to look for an email
    that will not come."""
    if not sending_on():
        return False
    if C.send_to_subscribers() and not _test_sender():
        return True
    test_inbox = normalize_email(C.env("ALERTS_TEST_INBOX"))
    return bool(test_inbox) and normalize_email(to) == test_inbox


def send(to: str, subject: str, html: str, text: str, headers: Optional[dict] = None) -> dict:
    """Send one email (or print it in dry run). Returns {"status", "id", "error"} where status is
    "dry_run", "sent", "blocked_not_test_inbox" or "error", and id is Resend's email id."""
    if C.dry_run():
        _print_dry_run(to, subject, text)
        return _result("dry_run")

    test_inbox = normalize_email(C.env("ALERTS_TEST_INBOX"))
    if not C.send_to_subscribers() and (not test_inbox or normalize_email(to) != test_inbox):
        return _result("blocked_not_test_inbox")

    key = C.env("RESEND_API_KEY")
    sender = C.env("ALERTS_FROM_EMAIL")
    if not key or not sender:
        return _result("error", error="not_configured: RESEND_API_KEY and ALERTS_FROM_EMAIL must be set")
    if "@" not in (to or ""):
        return _result("error", error="invalid_recipient")

    payload = {"from": sender, "to": [to.strip()], "subject": subject, "html": html, "text": text}
    if headers:
        payload["headers"] = dict(headers)
    request_headers = {"Authorization": f"Bearer {key}", "User-Agent": USER_AGENT}
    try:
        with _http_client() as client:
            for attempt in range(RETRIES_ON_429 + 1):
                response = client.post(RESEND_URL, json=payload, headers=request_headers)
                if response.status_code != 429 or attempt == RETRIES_ON_429 or "quota_exceeded" in response.text:
                    break
                time.sleep(_retry_after(response))
    except httpx.HTTPError as exc:
        return _result("error", error=f"network error: {type(exc).__name__}")

    if 200 <= response.status_code < 300:
        try:
            body = response.json()
        except ValueError:
            body = {}
        provider_id = body.get("id") if isinstance(body, dict) else None
        return _result("sent", provider_id=str(provider_id) if provider_id else None)
    return _result("error", error=_describe_error(response))
