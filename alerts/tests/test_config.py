"""The yes-or-no settings fail safe: only an explicit value changes them.

ALERTS_DRY_RUN stays on, and ALERTS_SEND_TO_SUBSCRIBERS stays off, unless the variable holds one of
the recognised spellings ("1", "true", "yes", "on" or "0", "false", "no", "off", in any letter case,
with spaces around them ignored). Unset, empty, a typo or any other word keeps the safe default.
"""
from __future__ import annotations

import pytest

from alerts import config as C

FLAG = "ALERTS_TEST_ONLY_FLAG"               # a name no real setting uses
TRUE_SPELLINGS = ["1", "true", "yes", "on", "TRUE", "True", "Yes", "ON", " true ", "\tyes\n"]
FALSE_SPELLINGS = ["0", "false", "no", "off", "FALSE", "False", "No", "OFF", " 0 ", "\toff\n"]
EMPTY = ["", " ", "\t\n"]
UNRECOGNISED = ["t", "y", "n", "f", "enabled", "disabled", "ture", "flase", "2", "-1", "00", "none",
                "null", "true!", "yes please", "o n"]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """No flag set, and no flag reported yet in this process."""
    for name in (FLAG, "ALERTS_DRY_RUN", "ALERTS_SEND_TO_SUBSCRIBERS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(C, "_flags_reported", set())


# ── env_flag ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("default", [True, False])
def test_unset_gives_the_default(default):
    assert C.env_flag(FLAG, default) is default


@pytest.mark.parametrize("default", [True, False])
@pytest.mark.parametrize("value", EMPTY)
def test_empty_gives_the_default(monkeypatch, value, default):
    monkeypatch.setenv(FLAG, value)
    assert C.env_flag(FLAG, default) is default


@pytest.mark.parametrize("default", [True, False])
@pytest.mark.parametrize("value", TRUE_SPELLINGS)
def test_explicit_true_spellings_mean_true(monkeypatch, value, default):
    monkeypatch.setenv(FLAG, value)
    assert C.env_flag(FLAG, default) is True


@pytest.mark.parametrize("default", [True, False])
@pytest.mark.parametrize("value", FALSE_SPELLINGS)
def test_explicit_false_spellings_mean_false(monkeypatch, value, default):
    monkeypatch.setenv(FLAG, value)
    assert C.env_flag(FLAG, default) is False


@pytest.mark.parametrize("default", [True, False])
@pytest.mark.parametrize("value", UNRECOGNISED)
def test_unrecognised_values_give_the_default(monkeypatch, value, default):
    monkeypatch.setenv(FLAG, value)
    assert C.env_flag(FLAG, default) is default


def test_an_unrecognised_value_is_reported_once_by_name_only(monkeypatch, capsys):
    monkeypatch.setenv(FLAG, "maybe-later")
    assert C.env_flag(FLAG, True) is True
    assert C.env_flag(FLAG, True) is True
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.count(FLAG) == 1 and "using its default (true)" in captured.err
    assert "maybe-later" not in captured.err                      # the value itself is never printed


def test_recognised_unset_and_empty_values_are_not_reported(monkeypatch, capsys):
    C.env_flag(FLAG, True)
    for value in ["", "  ", "true", "OFF", "0", "Yes"]:
        monkeypatch.setenv(FLAG, value)
        C.env_flag(FLAG, False)
    assert capsys.readouterr().err == ""


def test_flags_are_read_again_at_each_call(monkeypatch):
    monkeypatch.setenv(FLAG, "on")
    assert C.env_flag(FLAG, False) is True
    monkeypatch.setenv(FLAG, "off")
    assert C.env_flag(FLAG, True) is False
    monkeypatch.delenv(FLAG)
    assert C.env_flag(FLAG, True) is True


# ── ALERTS_DRY_RUN: on unless explicitly off ─────────────────────────────────
def test_dry_run_is_on_when_unset():
    assert C.dry_run() is True


@pytest.mark.parametrize("value", EMPTY + UNRECOGNISED + TRUE_SPELLINGS)
def test_dry_run_stays_on_unless_explicitly_off(monkeypatch, value):
    monkeypatch.setenv("ALERTS_DRY_RUN", value)
    assert C.dry_run() is True


@pytest.mark.parametrize("value", FALSE_SPELLINGS)
def test_dry_run_turns_off_only_for_an_explicit_false(monkeypatch, value):
    monkeypatch.setenv("ALERTS_DRY_RUN", value)
    assert C.dry_run() is False


# ── ALERTS_SEND_TO_SUBSCRIBERS: off unless explicitly on ─────────────────────
def test_send_to_subscribers_is_off_when_unset():
    assert C.send_to_subscribers() is False


@pytest.mark.parametrize("value", EMPTY + UNRECOGNISED + FALSE_SPELLINGS)
def test_send_to_subscribers_stays_off_unless_explicitly_on(monkeypatch, value):
    monkeypatch.setenv("ALERTS_SEND_TO_SUBSCRIBERS", value)
    assert C.send_to_subscribers() is False


@pytest.mark.parametrize("value", TRUE_SPELLINGS)
def test_send_to_subscribers_turns_on_only_for_an_explicit_true(monkeypatch, value):
    monkeypatch.setenv("ALERTS_SEND_TO_SUBSCRIBERS", value)
    assert C.send_to_subscribers() is True
