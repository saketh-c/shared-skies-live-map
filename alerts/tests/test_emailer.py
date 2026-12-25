"""Sending email (alerts/emailer.py): dry run, the test-inbox rule and the Resend request.

No test reaches the network: dry-run and blocked sends are checked with every httpx entry point
made to fail, and real sends go to an httpx.MockTransport.

GitHub sets GITHUB_ACTIONS=true for every step of a workflow, the test step included, and with it
the dry-run printout hides the recipient and leaves out an email it already printed. So the `env`
fixture unsets it and forgets what was printed: every test sees the printout as on Render, the
same on any machine, except the tests of the GitHub Actions printout, which set it on purpose.
"""
import json
import re

import httpx
import pytest

from alerts import emailer

TO = "name.last@gmail.com"
TEST_INBOX = "Test.Inbox@Example.org"
FAKE_KEY = "re_fake_key_for_tests_only"
SUBJECT = "Air alert for West Dallas"
TEXT = ("Air alert for West Dallas.\n\n"
        "Confirm: https://api.example/api/alerts/confirm?token=AbCdEf0123456789_-xyz\n"
        "Unsubscribe: https://api.example/api/alerts/unsubscribe?token=ZZZZzzzz0000-_\n")
HEADERS = {"List-Unsubscribe": "<https://api.example/api/alerts/unsubscribe?token=ZZZZzzzz0000-_>",
           "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}


@pytest.fixture
def env(monkeypatch):
    for name in ("ALERTS_DRY_RUN", "ALERTS_TEST_INBOX", "ALERTS_SEND_TO_SUBSCRIBERS", "RESEND_API_KEY",
                 "ALERTS_FROM_EMAIL", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(emailer.time, "sleep", lambda s: None)
    emailer.forget_printed()
    yield monkeypatch
    emailer.forget_printed()


@pytest.fixture
def no_network(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("the network must not be used")
    monkeypatch.setattr(httpx.Client, "send", fail)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", fail)
    monkeypatch.setattr(httpx, "post", fail)
    monkeypatch.setattr(emailer, "_http_client", fail)


@pytest.fixture
def resend(env):
    """Dry run off, the test inbox and a key set; requests go to a mock transport."""
    env.setenv("ALERTS_DRY_RUN", "false")
    env.setenv("ALERTS_TEST_INBOX", TEST_INBOX)
    env.setenv("RESEND_API_KEY", FAKE_KEY)
    env.setenv("ALERTS_FROM_EMAIL", "Shared Skies Alerts <alerts@example.org>")
    requests, answers = [], []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return answers.pop(0) if answers else httpx.Response(200, json={"id": "re_email_123"})

    env.setattr(emailer, "_http_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    return requests, answers


# ── delivers_to: what the sign-up API asks before it takes a sign-up ────────
CASES = [   # (ALERTS_DRY_RUN, ALERTS_SEND_TO_SUBSCRIBERS, RESEND_API_KEY, ALERTS_FROM_EMAIL, address, delivered)
    (None, None, FAKE_KEY, "alerts@example.org", TEST_INBOX, False),         # dry run by default
    ("true", "true", FAKE_KEY, "alerts@example.org", TO, False),
    ("false", None, FAKE_KEY, "alerts@example.org", TO, False),               # test inbox only
    ("false", None, FAKE_KEY, "alerts@example.org", " test.inbox@EXAMPLE.org ", True),
    ("false", "true", FAKE_KEY, "alerts@example.org", TO, True),
    ("false", "true", None, "alerts@example.org", TO, False),                 # Resend not set up
    ("false", "true", FAKE_KEY, None, TO, False),
    ("false", "yes please", FAKE_KEY, "alerts@example.org", TO, False),      # unclear: the safe side
]
TEST_SENDER = "Shared Skies Alerts <onboarding@resend.dev>"


@pytest.mark.parametrize("dry, subscribers, key, sender, to, delivered", CASES)
def test_delivers_to_says_whether_send_would_hand_the_email_to_resend(env, capsys, dry, subscribers, key,
                                                                      sender, to, delivered):
    for name, value in (("ALERTS_DRY_RUN", dry), ("ALERTS_SEND_TO_SUBSCRIBERS", subscribers),
                        ("RESEND_API_KEY", key), ("ALERTS_FROM_EMAIL", sender)):
        if value is not None:
            env.setenv(name, value)
    env.setenv("ALERTS_TEST_INBOX", TEST_INBOX)
    assert emailer.delivers_to(to) is delivered
    assert emailer.sending_on() is (dry == "false" and key is not None and sender is not None)   # an inbox is set
    posted = []
    env.setattr(emailer, "_http_client", lambda: httpx.Client(transport=httpx.MockTransport(
        lambda request: posted.append(request) or httpx.Response(200, json={"id": "re_1"}))))
    result = emailer.send(to, SUBJECT, "<p>html</p>", TEXT, HEADERS)
    assert (result["status"] == "sent") is delivered and (len(posted) == 1) is delivered


def test_with_resends_test_sender_only_the_test_inbox_counts_as_reached(env):
    """onboarding@resend.dev delivers only to the Resend account's own address. An address of our own is
    any other one, whatever its spelling."""
    for name, value in (("ALERTS_DRY_RUN", "false"), ("ALERTS_SEND_TO_SUBSCRIBERS", "true"),
                        ("RESEND_API_KEY", FAKE_KEY), ("ALERTS_TEST_INBOX", TEST_INBOX)):
        env.setenv(name, value)
    for sender, everyone in ((TEST_SENDER, False), (TEST_SENDER.upper(), False), ("onboarding@resend.dev", False),
                             ("Shared Skies Alerts <alerts@example.org>", True), ("alerts@notresend.dev", True)):
        env.setenv("ALERTS_FROM_EMAIL", sender)
        assert emailer.sending_on() is True and emailer.delivers_to(TEST_INBOX) is True
        assert emailer.delivers_to(TO) is everyone, sender


@pytest.mark.parametrize("inbox", [None, "", "   "])
def test_with_no_test_inbox_set_email_goes_nowhere_until_it_goes_to_every_subscriber(env, no_network, inbox):
    """Dry run off and Resend set up, but ALERTS_TEST_INBOX unset, empty or blank: while email goes
    only to the test inbox it can go to nobody, so sending_on is False (and the sign-up API closes
    sign-up to everyone). Once ALERTS_SEND_TO_SUBSCRIBERS is on, email goes to every subscriber."""
    env.setenv("ALERTS_DRY_RUN", "false")
    env.setenv("RESEND_API_KEY", FAKE_KEY)
    env.setenv("ALERTS_FROM_EMAIL", "alerts@example.org")
    if inbox is not None:
        env.setenv("ALERTS_TEST_INBOX", inbox)
    assert emailer.sending_on() is False and emailer.delivers_to(TO) is False
    assert emailer.send(TO, SUBJECT, "<p>html</p>", TEXT, HEADERS)["status"] == "blocked_not_test_inbox"
    env.setenv("ALERTS_SEND_TO_SUBSCRIBERS", "true")
    assert emailer.sending_on() is True and emailer.delivers_to(TO) is True


# ── Dry run ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("flag", [None, "true", "1"])
def test_dry_run_prints_a_masked_summary_and_sends_nothing(env, no_network, capsys, flag):
    if flag is not None:
        env.setenv("ALERTS_DRY_RUN", flag)
    result = emailer.send(TO, SUBJECT, "<p>html</p>", TEXT, HEADERS)
    assert result == {"status": "dry_run", "id": None, "error": None}
    out = capsys.readouterr().out
    assert "  to:      n***@g***.com\n" in out and TO not in out
    assert "Air alert for West Dallas" in out and "Air alert for West Dallas." in out    # subject and body
    assert "token=***" in out
    assert "AbCdEf0123456789" not in out and "ZZZZzzzz0000" not in out                # no usable tokens


# ── Dry run in GitHub Actions, whose logs are public ─────────────────────────
@pytest.fixture
def actions(env):
    """As in a GitHub Actions step: GITHUB_ACTIONS=true."""
    env.setenv("GITHUB_ACTIONS", "true")
    return env


def printed(out: str) -> list[str]:
    """The dry-run summaries in printed output, one string each."""
    return ["[alerts] DRY RUN" + part for part in out.split("[alerts] DRY RUN")[1:]]


@pytest.mark.parametrize("value", ["true", "True", " TRUE "])
def test_in_github_actions_the_recipient_is_never_shown(env, no_network, capsys, value):
    env.setenv("GITHUB_ACTIONS", value)                                # GitHub sets "true"
    assert emailer.in_github_actions() is True
    result = emailer.send(TO, SUBJECT, "<p>html</p>", TEXT, HEADERS)
    assert result == {"status": "dry_run", "id": None, "error": None}
    [summary] = printed(capsys.readouterr().out)
    assert "  to:      (not shown in GitHub Actions logs)\n" in summary
    assert "n***" not in summary and "g***" not in summary and "name.last" not in summary and "gmail" not in summary
    assert f"  subject: {SUBJECT}\n" in summary and "    Air alert for West Dallas." in summary
    assert "token=***" in summary and "AbCdEf0123456789" not in summary and "ZZZZzzzz0000" not in summary


def test_in_github_actions_the_same_email_is_printed_once(actions, no_network, capsys):
    # The same alert for three people: the unsubscribe tokens differ, nothing else.
    for to, token in ((TO, "ZZZZzzzz0000-_"), ("second.person@example.org", "Second_token_000000"),
                      ("third@example.net", "Third%2Ftoken%3D")):
        result = emailer.send(to, SUBJECT, "<p>html</p>", TEXT.replace("ZZZZzzzz0000-_", token), HEADERS)
        assert result == {"status": "dry_run", "id": None, "error": None}     # each still answers dry_run
    out = capsys.readouterr().out
    assert len(printed(out)) == 1 and "Second_token" not in out and "Third" not in out
    assert "second.person" not in out and "s***@" not in out and "third@" not in out
    # A different subject, or a different text, is a different email.
    emailer.send(TO, "Air quality is improving", "<p>html</p>", TEXT, HEADERS)
    emailer.send(TO, SUBJECT, "<p>html</p>", TEXT + "One more line.\n", HEADERS)
    emailer.send(TO, SUBJECT, "<p>other html</p>", TEXT, HEADERS)      # the HTML is never printed
    assert len(printed(capsys.readouterr().out)) == 2
    # Only digests are kept, never the text.
    assert len(emailer._printed) == 3 and all(re.fullmatch(r"[0-9a-f]{64}", d) for d in emailer._printed)
    emailer.forget_printed()
    emailer.send(TO, SUBJECT, "<p>html</p>", TEXT, HEADERS)
    assert len(printed(capsys.readouterr().out)) == 1


@pytest.mark.parametrize("value", [None, "", "false", "0"])
def test_outside_github_actions_every_email_is_printed_with_the_masked_recipient(env, no_network, capsys, value):
    if value is not None:
        env.setenv("GITHUB_ACTIONS", value)
    assert emailer.in_github_actions() is False
    for _ in range(3):
        emailer.send(TO, SUBJECT, "<p>html</p>", TEXT, HEADERS)
    summaries = printed(capsys.readouterr().out)
    assert len(summaries) == 3 and all("  to:      n***@g***.com\n" in s for s in summaries)
    assert emailer._printed == set()


# ── The test-inbox rule ──────────────────────────────────────────────────────
def test_with_dry_run_off_other_addresses_are_blocked(env, no_network):
    env.setenv("ALERTS_DRY_RUN", "false")
    env.setenv("ALERTS_TEST_INBOX", TEST_INBOX)
    env.setenv("RESEND_API_KEY", FAKE_KEY)
    env.setenv("ALERTS_FROM_EMAIL", "alerts@example.org")
    assert emailer.send(TO, "s", "h", "t") == {"status": "blocked_not_test_inbox", "id": None, "error": None}


def test_without_a_test_inbox_everything_is_blocked(env, no_network):
    env.setenv("ALERTS_DRY_RUN", "false")
    env.setenv("RESEND_API_KEY", FAKE_KEY)
    env.setenv("ALERTS_FROM_EMAIL", "alerts@example.org")
    assert emailer.send(TO, "s", "h", "t")["status"] == "blocked_not_test_inbox"
    assert emailer.send("", "s", "h", "t")["status"] == "blocked_not_test_inbox"


def test_the_test_inbox_gets_the_right_request(resend):
    requests, _ = resend
    result = emailer.send("  test.inbox@EXAMPLE.org ", "Air alert for West Dallas", "<p>html</p>", TEXT, HEADERS)
    assert result == {"status": "sent", "id": "re_email_123", "error": None}
    assert len(requests) == 1
    req = requests[0]
    assert req.method == "POST" and str(req.url) == "https://api.resend.com/emails"
    assert req.headers["authorization"] == f"Bearer {FAKE_KEY}"
    assert req.headers["content-type"] == "application/json"
    assert json.loads(req.content) == {
        "from": "Shared Skies Alerts <alerts@example.org>",
        "to": ["test.inbox@EXAMPLE.org"],
        "subject": "Air alert for West Dallas",
        "html": "<p>html</p>",
        "text": TEXT,
        "headers": HEADERS,
    }


def test_no_headers_means_no_headers_field(resend):
    requests, _ = resend
    emailer.send(TEST_INBOX, "s", "h", "t")
    assert "headers" not in json.loads(requests[0].content)


def test_sending_to_subscribers_needs_the_explicit_flag(resend, env):
    requests, _ = resend
    assert emailer.send(TO, "s", "h", "t")["status"] == "blocked_not_test_inbox"
    assert requests == []
    env.setenv("ALERTS_SEND_TO_SUBSCRIBERS", "true")
    assert emailer.send(TO, "s", "h", "t")["status"] == "sent"
    assert json.loads(requests[0].content)["to"] == [TO]


# ── Errors ───────────────────────────────────────────────────────────────────
def test_missing_key_or_sender_is_an_error_without_a_request(env, no_network):
    env.setenv("ALERTS_DRY_RUN", "false")
    env.setenv("ALERTS_TEST_INBOX", TEST_INBOX)
    result = emailer.send(TEST_INBOX, "s", "h", "t")
    assert result["status"] == "error" and result["error"].startswith("not_configured")


def test_resend_errors_are_reported_without_addresses_or_key(resend):
    requests, answers = resend
    answers.append(httpx.Response(403, json={
        "statusCode": 403, "name": "validation_error",
        "message": "You can only send testing emails to your own email address (owner.person@gmail.com)."}))
    result = emailer.send(TEST_INBOX, "s", "h", "t")
    assert result["status"] == "error" and result["id"] is None
    assert result["error"].startswith("resend 403 validation_error")
    assert "o***@g***.com" in result["error"]
    assert "owner.person" not in result["error"] and FAKE_KEY not in result["error"]
    assert len(requests) == 1                                   # errors other than 429 are not retried


def test_a_429_is_retried_then_sent(resend):
    requests, answers = resend
    answers.append(httpx.Response(429, headers={"retry-after": "1"}, json={"name": "rate_limit_exceeded"}))
    assert emailer.send(TEST_INBOX, "s", "h", "t")["status"] == "sent"
    assert len(requests) == 2


def test_a_429_that_persists_is_an_error(resend):
    requests, answers = resend
    answers.extend(httpx.Response(429, json={"name": "rate_limit_exceeded"}) for _ in range(5))
    result = emailer.send(TEST_INBOX, "s", "h", "t")
    assert result["status"] == "error" and "429" in result["error"]
    assert len(requests) == emailer.RETRIES_ON_429 + 1


@pytest.mark.parametrize("name", ["daily_quota_exceeded", "monthly_quota_exceeded"])
def test_when_the_quota_is_used_up_there_is_no_second_try(resend, name):
    """Waiting a second does not help then: the free plan's 100 emails a day are gone. With many
    readers, two more tries for each of them would only cost the run its time."""
    requests, answers = resend
    answers.extend(httpx.Response(429, json={"name": name, "message": "You have reached your quota"}) for _ in range(5))
    result = emailer.send(TEST_INBOX, "s", "h", "t")
    assert result["status"] == "error" and result["error"].startswith(f"resend 429 {name}") and len(requests) == 1


@pytest.mark.parametrize("error, code", [
    ("resend 429 daily_quota_exceeded: You (o***@g***.com) have reached your quota", "resend 429 daily_quota_exceeded"),
    ("resend 403 validation_error", "resend 403 validation_error"),
    ("resend 500 error: <html>name@example.org</html>", "resend 500 error"),
    ("network error: ReadTimeout", "network error ReadTimeout"),
    ("not_configured: RESEND_API_KEY and ALERTS_FROM_EMAIL must be set", "not_configured"),
    ("invalid_recipient", "invalid_recipient"), ("out of time", "out of time"), ("InvalidToken", "InvalidToken"),
    ("name@example.org was refused", "name"), ("", "unknown error"), (None, "unknown error"),
])
def test_the_public_log_gets_only_the_fixed_part_of_an_error(error, code):
    assert emailer.error_code(error) == code and "@" not in code


def test_network_errors_are_reported_without_the_key(env):
    env.setenv("ALERTS_DRY_RUN", "false")
    env.setenv("ALERTS_TEST_INBOX", TEST_INBOX)
    env.setenv("RESEND_API_KEY", FAKE_KEY)
    env.setenv("ALERTS_FROM_EMAIL", "alerts@example.org")

    def refuse(request):
        raise httpx.ConnectError("connection refused", request=request)

    env.setattr(emailer, "_http_client", lambda: httpx.Client(transport=httpx.MockTransport(refuse)))
    result = emailer.send(TEST_INBOX, "s", "h", "t")
    assert result == {"status": "error", "id": None, "error": "network error: ConnectError"}


# ── Helpers ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("address, masked", [
    ("name@gmail.com", "n***@g***.com"),
    ("Name.Last@Sub.Example.org", "N***@S***.org"),
    ("a@b.co.uk", "a***@b***.uk"),
    ("x@localhost", "x***@l***"),
    ("no-at-sign", "***"),
    ("", "***"),
    (None, "***"),
])
def test_mask_email(address, masked):
    assert emailer.mask_email(address) == masked


def test_redact_tokens():
    assert emailer.redact_tokens("a?token=abc_DEF-1&x=1 b token=zz") == "a?token=***&x=1 b token=***"


@pytest.mark.parametrize("text, redacted", [
    # Percent-escapes and other characters are hidden too, not only [A-Za-z0-9_-].
    ("/confirm?token=abc%2Fdef%3D%3D&lang=es", "/confirm?token=***&lang=es"),
    ("/confirm?token=a.b~c!d$e(f)*g+h,i;j:k@l=m", "/confirm?token=***"),
    # At the very end of the text.
    ("Confirm: https://api.example/api/alerts/confirm?token=AbCdEf0123456789_-xyz",
     "Confirm: https://api.example/api/alerts/confirm?token=***"),
    # Followed by &, by a double quote (an HTML attribute), by a line break.
    ("/unsubscribe?token=AbC123&x=1", "/unsubscribe?token=***&x=1"),
    ('<a href="https://api.example/api/alerts/confirm?token=AbC%2B123">Confirm</a>',
     '<a href="https://api.example/api/alerts/confirm?token=***">Confirm</a>'),
    ("Confirm: https://api.example/api/alerts/confirm?token=AbC123\nThen wait.\r\nDone",
     "Confirm: https://api.example/api/alerts/confirm?token=***\nThen wait.\r\nDone"),
    # Followed by a single quote, an angle bracket (List-Unsubscribe), a #, a space or a tab.
    ("href='/confirm?token=AbC123'", "href='/confirm?token=***'"),
    ("<https://api.example/api/alerts/unsubscribe?token=AbC123>",
     "<https://api.example/api/alerts/unsubscribe?token=***>"),
    ("/confirm?token=AbC123#top", "/confirm?token=***#top"),
    ("token=AbC123 and\ttoken=XyZ789\tok", "token=*** and\ttoken=***\tok"),
])
def test_redact_tokens_hides_the_whole_value(text, redacted):
    assert emailer.redact_tokens(text) == redacted


@pytest.mark.parametrize("text", [
    "Air alert for West Dallas.\n\nNo link here.", "", "token=", "/confirm?token=&x=1",
    "tokens and token holders", "https://site.example/?tab=alerts&zip=75212#map",
])
def test_redact_tokens_leaves_text_without_a_token_alone(text):
    assert emailer.redact_tokens(text) == text


def test_redact_tokens_of_nothing_is_empty():
    assert emailer.redact_tokens(None) == ""
