"""Keep the hourly job hourly.

GitHub starts this repository's scheduled workflows only a few times a day, whatever their cron says
(1 to 6 times a day from 2026-12-13 to 2026-12-23), so the alerts job keeps its own time:

* When a normal hourly run ends, `.github/workflows/alerts_hourly.yml` runs `python3 -m alerts.timer set`.
  Unless a timer is already waiting, that starts `.github/workflows/alerts_timer.yml`.
* That workflow first waits on the GitHub environment ENVIRONMENT, whose wait timer is WAIT_MIN minutes (the
  wait uses no runner). Then `python3 -m alerts.timer start` starts the next hourly run at MINUTE minutes
  past the hour.

It cannot run away:

* One timer at a time. `set` does nothing while a timer is waiting or running.
* Every link really waits. `start` refuses, and fails its run, when less than MIN_WAIT_MIN minutes have passed
  since its timer was set. (GitHub creates a missing environment without a wait, so a deleted or renamed
  environment would otherwise make the two workflows start each other without a pause.)
* At most MAX_RUNS_PER_DAY hourly runs in any 24 hours, however they were started.
* The repository variable ALERTS_TIMER set to "off" stops it (both workflows check it).

If a link is ever lost, the cron schedule in alerts_hourly.yml still starts a run a few times a day, and that
run sets the timer again.

Standard library only: both workflows run it on a bare runner, with GitHub's own short-lived token.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Optional

API = "https://api.github.com"
HOURLY = "alerts_hourly.yml"
TIMER = "alerts_timer.yml"
ENVIRONMENT = "alerts-timer"    # a GitHub environment of this repository (Settings, Environments)
WAIT_MIN = 55                   # its wait timer. A run takes 2 to 6 minutes, so the next one can start on time
MIN_WAIT_MIN = 30               # `start` refuses to start a run sooner than this after its timer was set
MINUTE = 7                      # PurpleAir's last full hour is complete a few minutes after the hour
EARLY_MIN = 12                  # up to this many minutes early, `start` waits for MINUTE instead
MAX_RUNS_PER_DAY = 36           # 24 on time, plus GitHub's own few and some by hand
ACTIVE = ("waiting", "queued", "pending", "requested", "in_progress")
RETRY_DELAYS = (5, 15, 45)      # seconds, after GitHub's API fails to answer


def _api(path: str, body: Optional[dict] = None) -> Optional[dict]:
    """One call to GitHub's API: GET, or POST with `body`. Returns the JSON answer (None if it is empty).
    A 5xx answer, a 429 and a network failure are tried again; any other error answer raises at once."""
    request = urllib.request.Request(
        f"{API}/repos/{os.environ['GITHUB_REPOSITORY']}/{path}",
        data=None if body is None else json.dumps(body).encode("utf-8"),
        headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
                 "Content-Type": "application/json", "User-Agent": "shared-skies-alerts-timer",
                 "X-GitHub-Api-Version": "2022-11-28"})
    for delay in (*RETRY_DELAYS, None):
        try:
            with urllib.request.urlopen(request, timeout=30) as answer:
                raw = answer.read()
            return json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            if delay is None or not (error.code >= 500 or error.code == 429):
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if delay is None:
                raise
        time.sleep(delay)
    return None  # not reached: the last try returns or raises


def _count(workflow: str, query: str) -> int:
    return int(_api(f"actions/workflows/{workflow}/runs?per_page=1&{query}")["total_count"])


def _dispatch(workflow: str) -> None:
    _api(f"actions/workflows/{workflow}/dispatches", {"ref": "main"})


def seconds_early(now: datetime) -> int:
    """How long `start` waits so the run begins at MINUTE past the hour: 0 unless that is at most EARLY_MIN
    minutes away. A chain that began at another minute moves a little earlier each hour until it gets there."""
    on_time = now.replace(minute=MINUTE, second=0, microsecond=0)
    if on_time < now:
        on_time += timedelta(hours=1)
    early = (on_time - now).total_seconds()
    return int(early) if early <= EARLY_MIN * 60 else 0


def refusal(waited_min: float, runs_24h: int) -> Optional[str]:
    """Why `start` must not start a run, or None."""
    if waited_min < MIN_WAIT_MIN:
        return (f"this timer waited only {waited_min:.0f} minutes, not {WAIT_MIN}: check the wait timer of the "
                f'"{ENVIRONMENT}" environment in the repository settings')
    if runs_24h >= MAX_RUNS_PER_DAY:
        return f"{runs_24h} hourly runs started in the last 24 hours (the limit is {MAX_RUNS_PER_DAY})"
    return None


def set_timer() -> int:
    """Start the timer workflow, unless one is waiting or running already."""
    active = sum(_count(TIMER, f"status={status}") for status in ACTIVE)
    if active:
        print("A timer for the next run is already set.")
        return 0
    _dispatch(TIMER)
    print(f"Timer set: the next hourly run starts in about an hour, at {MINUTE} minutes past.")
    return 0


def start() -> int:
    """Start the next hourly run, now that this timer has waited."""
    now = datetime.now(timezone.utc)
    created = datetime.fromisoformat(
        _api(f"actions/runs/{os.environ['GITHUB_RUN_ID']}")["created_at"].replace("Z", "+00:00"))
    since = (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    reason = refusal((now - created).total_seconds() / 60, _count(HOURLY, f"created=%3E%3D{since}"))
    if reason:
        print(f"::error title=Next hourly run not started::{reason}. GitHub's own schedule still starts a few "
              f"runs a day, and the next one sets the timer again.")
        return 1
    early = seconds_early(now)
    if early:
        print(f"{early} seconds early: waiting until {MINUTE} minutes past the hour.")
        sys.stdout.flush()
        time.sleep(early)
    _dispatch(HOURLY)
    print("Next hourly run started.")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    commands = {"set": set_timer, "start": start}
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or args[0] not in commands:
        print("usage: python3 -m alerts.timer set|start", file=sys.stderr)
        return 2
    return commands[args[0]]()


if __name__ == "__main__":
    sys.exit(main())
