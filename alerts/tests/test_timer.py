"""The timer that keeps the hourly job hourly (alerts/timer.py and its two workflows)."""
import io
import json
import re
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from alerts import timer as T

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
UTC = timezone.utc


def at(hour, minute, second=0, day=23):
    return datetime(2026, 12, day, hour, minute, second, tzinfo=UTC)


class GitHub:
    """A stand-in for GitHub's API: the runs of both workflows, and what was started."""

    def __init__(self, monkeypatch, *, now, created=None, runs_24h=0, active=None):
        self.started, self.slept, self.queries = [], [], []
        self.runs_24h, self.active = runs_24h, active or {}
        self.created = created or now
        monkeypatch.setenv("GITHUB_RUN_ID", "42")
        monkeypatch.setattr(T, "_api", self.api)
        monkeypatch.setattr(T.time, "sleep", self.slept.append)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return now.astimezone(tz)
        monkeypatch.setattr(T, "datetime", Clock)

    def api(self, path, body=None):
        if body is not None:
            assert body == {"ref": "main"}
            self.started.append(re.fullmatch(r"actions/workflows/(\w+\.yml)/dispatches", path).group(1))
            return None
        self.queries.append(path)
        if path == "actions/runs/42":
            return {"created_at": self.created.strftime("%Y-%m-%dT%H:%M:%SZ")}
        workflow, query = re.fullmatch(r"actions/workflows/(\w+\.yml)/runs\?per_page=1&(.+)", path).groups()
        if workflow == T.HOURLY:
            assert re.fullmatch(r"created=%3E%3D2026-12-\d\dT\d\d:\d\d:\d\dZ", query)
            return {"total_count": self.runs_24h}
        return {"total_count": self.active.get(query.removeprefix("status="), 0)}


# ── when to start ────────────────────────────────────────────────────────────
@pytest.mark.parametrize("now, seconds", [
    (at(12, 7), 0),               # on time
    (at(12, 7, 1), 0),            # just late: start now
    (at(12, 4, 40), 140),         # the usual case: a couple of minutes early
    (at(12, 0), 420),
    (at(11, 55), 720),            # the most it waits
    (at(11, 54, 59), 0),          # earlier than that: start now and come back a little earlier next hour
    (at(12, 30), 0),
    (at(23, 58), 540),            # across midnight
])
def test_it_waits_for_seven_past_only_when_that_is_close(now, seconds):
    assert T.seconds_early(now) == seconds


def test_start_refuses_when_the_timer_did_not_wait():
    """GitHub creates a missing environment without a wait timer. Then each link would start at once."""
    assert "waited only 0 minutes" in T.refusal(0.2, 5)
    assert "waited only 29 minutes" in T.refusal(29.4, 5)
    assert T.refusal(30, 5) is None


def test_start_refuses_past_the_daily_limit():
    assert T.refusal(56, T.MAX_RUNS_PER_DAY - 1) is None
    assert "36 hourly runs" in T.refusal(56, T.MAX_RUNS_PER_DAY)


def test_start_waits_for_seven_past_and_starts_one_run(monkeypatch, capsys):
    now = at(12, 5)
    hub = GitHub(monkeypatch, now=now, created=now - timedelta(minutes=55), runs_24h=24)
    assert T.main(["start"]) == 0
    assert hub.started == [T.HOURLY] and hub.slept == [120]
    assert any("created=%3E%3D2026-12-22T12:05:00Z" in q for q in hub.queries)
    assert "Next hourly run started." in capsys.readouterr().out


def test_a_timer_that_did_not_wait_starts_nothing_and_fails(monkeypatch, capsys):
    now = at(12, 5)
    hub = GitHub(monkeypatch, now=now, created=now - timedelta(seconds=20), runs_24h=3)
    assert T.main(["start"]) == 1
    assert hub.started == [] and hub.slept == []
    out = capsys.readouterr().out
    assert out.startswith("::error title=Next hourly run not started::") and '"alerts-timer" environment' in out


def test_past_the_daily_limit_it_starts_nothing(monkeypatch):
    now = at(12, 5)
    hub = GitHub(monkeypatch, now=now, created=now - timedelta(minutes=55), runs_24h=T.MAX_RUNS_PER_DAY)
    assert T.main(["start"]) == 1 and hub.started == []


# ── one timer at a time ──────────────────────────────────────────────────────
@pytest.mark.parametrize("status", T.ACTIVE)
def test_no_second_timer_while_one_is_active(monkeypatch, status):
    hub = GitHub(monkeypatch, now=at(12, 10), active={status: 1})
    assert T.main(["set"]) == 0 and hub.started == []


def test_a_finished_run_sets_the_timer(monkeypatch):
    hub = GitHub(monkeypatch, now=at(12, 10))
    assert T.main(["set"]) == 0 and hub.started == [T.TIMER]


def test_only_the_two_commands_exist(capsys):
    assert T.main([]) == 2 and T.main(["stop"]) == 2 and T.main(["set", "start"]) == 2


# ── the chain over a week ────────────────────────────────────────────────────
@pytest.mark.parametrize("first", [at(0, 7), at(0, 52), at(0, 25)])
def test_the_chain_runs_once_an_hour_and_settles_at_seven_past(first):
    """Each run takes 2 to 6 minutes, then the timer waits WAIT_MIN minutes. Every hour gets one run, the
    daily limit is never near, and from any first minute the runs reach 7 minutes past and stay there."""
    begin, starts, step = first, [], 0
    while begin < first + timedelta(days=7):
        starts.append(begin)
        step += 1
        ready = begin + timedelta(minutes=(2, 3, 2, 6, 2)[step % 5], seconds=50) + timedelta(minutes=T.WAIT_MIN)
        begin = ready + timedelta(seconds=T.seconds_early(ready))
    gaps = [(b - a).total_seconds() / 60 for a, b in zip(starts, starts[1:])]
    assert min(gaps) >= T.WAIT_MIN and max(gaps) <= 62
    assert max(sum(1 for s in starts if t <= s < t + timedelta(hours=24)) for t in starts) <= 25
    settled = [s.minute for s in starts[-72:]]
    assert set(settled) <= {T.MINUTE, T.MINUTE + 1, T.MINUTE + 2}
    assert T.MAX_RUNS_PER_DAY >= 25 + 6     # room for GitHub's own scheduled runs


def test_a_broken_environment_cannot_loop():
    """With no wait at all, the first link refuses, so nothing starts the next one."""
    assert T.refusal(0.5, 0) and T.MIN_WAIT_MIN * 2 >= 60     # and never more than two runs an hour


# ── GitHub's API ─────────────────────────────────────────────────────────────
class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(code):
    return urllib.error.HTTPError("https://api.github.com/x", code, "error", {}, io.BytesIO(b"{}"))


@pytest.fixture
def web(monkeypatch):
    """Scripted answers for urlopen; records the requests and the waits between them."""
    seen = {"requests": [], "sleeps": [], "answers": []}

    def urlopen(request, timeout):
        assert timeout == 30
        seen["requests"].append(request)
        answer = seen["answers"].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Answer(answer)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GH_TOKEN", "a-token")
    monkeypatch.setattr(T.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(T.time, "sleep", seen["sleeps"].append)
    return seen


def test_a_dispatch_posts_the_branch_with_the_token(web):
    web["answers"] = [b""]
    assert T._api("actions/workflows/alerts_timer.yml/dispatches", {"ref": "main"}) is None
    request = web["requests"][0]
    assert request.get_method() == "POST" and json.loads(request.data) == {"ref": "main"}
    assert request.full_url == ("https://api.github.com/repos/owner/repo/actions/workflows/"
                                "alerts_timer.yml/dispatches")
    assert request.get_header("Authorization") == "Bearer a-token"


def test_a_read_is_a_get(web):
    web["answers"] = [b'{"total_count": 2}']
    assert T._count(T.TIMER, "status=waiting") == 2
    assert web["requests"][0].get_method() == "GET"
    assert web["requests"][0].full_url.endswith("/alerts_timer.yml/runs?per_page=1&status=waiting")


def test_outages_are_tried_again(web):
    web["answers"] = [http_error(502), urllib.error.URLError("down"), http_error(429), b'{"total_count": 0}']
    assert T._count(T.HOURLY, "x=1") == 0
    assert web["sleeps"] == list(T.RETRY_DELAYS)


def test_after_the_last_try_the_failure_is_raised(web):
    web["answers"] = [http_error(503)] * 4
    with pytest.raises(urllib.error.HTTPError):
        T._api("actions/runs/1")
    assert len(web["requests"]) == 4


def test_a_refusal_from_github_is_not_tried_again(web):
    web["answers"] = [http_error(403)]
    with pytest.raises(urllib.error.HTTPError):
        T._api("actions/runs/1")
    assert web["sleeps"] == []


# ── the workflows ────────────────────────────────────────────────────────────
def job(workflow, name):
    text = (WORKFLOWS / workflow).read_text()
    return re.search(rf"(?ms)^  {name}:\n(.*?)(?=^  \S|\Z)", text).group(1)


def test_the_timer_workflow_waits_on_the_environment_without_deployment_records():
    text = (WORKFLOWS / T.TIMER).read_text()
    start = job(T.TIMER, "start_next_run")
    assert f"    environment:\n      name: {T.ENVIRONMENT}\n      deployment: false\n" in start
    assert "vars.ALERTS_TIMER != 'off'" in start and "github.ref == 'refs/heads/main'" in start
    assert re.search(r"(?m)^on:\n  workflow_dispatch:\n\n", text), "only a dispatch starts it"
    assert "permissions: {}\n" in text and "      actions: write" in start
    assert int(re.search(r"(?m)^    timeout-minutes: (\d+)$", start).group(1)) > T.EARLY_MIN
    assert "group: alerts-timer\n  cancel-in-progress: false\n" in text
    assert "python3 -m alerts.timer start" in start


def test_every_normal_hourly_run_sets_the_timer():
    set_job = job(T.HOURLY, "set_timer")
    condition = re.search(r"(?m)^    if: (.+)$", set_job).group(1)
    for part in ("!cancelled()", "!github.event.inputs.force_test_alert", "vars.ALERTS_TIMER != 'off'",
                 "github.ref == 'refs/heads/main'"):
        assert part in condition
    assert "    needs: run\n" in set_job and "python3 -m alerts.timer set" in set_job
    assert "secrets." not in set_job, "the timer needs no key"
    # The job that holds the keys keeps the workflow's read-only token.
    assert "permissions:" not in job(T.HOURLY, "run")
    assert '- cron: "7 * * * *"' in (WORKFLOWS / T.HOURLY).read_text(), "the schedule stays as the backup"


def test_the_waits_fit_together():
    assert T.MIN_WAIT_MIN < T.WAIT_MIN < 60
    assert 0 < T.MINUTE < T.EARLY_MIN < 20
