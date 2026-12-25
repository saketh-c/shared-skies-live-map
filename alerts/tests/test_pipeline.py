"""End to end on a synthetic panel: table, training, evaluation, replays, message cases, report."""
import json
import shutil

import numpy as np
import pytest

from alerts import config as C
from alerts import report as R


@pytest.fixture()
def out_dirs(tmp_path, monkeypatch):
    for d in ("models", "eval", "replay"):
        (tmp_path / d).mkdir()
    monkeypatch.setattr(C, "REPLAY", tmp_path / "replay")
    monkeypatch.setattr(C, "EVAL", tmp_path / "eval")
    monkeypatch.setattr(C, "MODELS", tmp_path / "models")
    return tmp_path


def test_pipeline_end_to_end(out_dirs, monkeypatch):
    from alerts import dataset as D, evaluate as EV, report as R, train as TR
    from alerts.tests.synthetic import make_panel
    P = make_panel(n_sensors=6, seed=3)
    table = D.build_table(P)
    assert set(table["split"].unique()) == {"train", "validation", "test"}
    held = table.loc[table["held_out"], "sensor_index"].unique()
    assert len(held) == 1                                        # 20% of 6 sensors, rounded
    grid = {"num_leaves": (15,), "learning_rate": (0.05,), "min_child_samples": (20,)}
    out = TR.run(table, models_dir=out_dirs / "models", eval_dir=out_dirs / "eval", grid=grid, level2_events=0)
    assert 0 < out["level1"]["threshold"]["threshold"] < 1
    assert (out_dirs / "models" / "forecast_v1.txt").exists() and (out_dirs / "eval" / "training_curve.png").exists()
    monkeypatch.setattr(EV, "sensor_zips", lambda lat, lon: ["75212", "75212", "75216", "75216", None, "75201"])
    res = EV.run(P, table, EV.load_models(out_dirs / "models"), n_boot=50, do_shap=True, do_fairness=False,
                 eval_dir=out_dirs / "eval")
    ours = res["all_test_sensors"]["ours"]
    assert ours["events"] > 0 and ours["hit_rate"] is not None
    assert res["all_test_sensors"]["current"]["alerts_outside_events"] == 0
    assert len(res["shap"]["top5"]) == 5
    for r in res["replays"]:
        doc = json.loads((out_dirs / "replay" / f"{r['event_id']}.json").read_text())
        assert len(doc["hours"]) == 19 and doc["hours"][12]["offset_h"] == 0
        assert doc["first_alert_offset_h"] <= -1
    doc = json.loads((out_dirs / "eval" / "message_cases.json").read_text())
    cases = doc["cases"]
    assert cases and {c["kind"] for c in cases} <= {"forecast", "sensor_first", "improving"}
    # alerts of one episode at a sensor lead to the same improving hour: that note is one case, not several
    keys = [(c["kind"], c["source"]["sensor_index"], c["source"]["time_utc"]) for c in cases]
    assert len(set(keys)) == len(keys) == doc["unique_cases"] == res["message_cases"]["unique_cases"]
    ds = D.summarise(P, table)
    (out_dirs / "eval" / "dataset_summary.json").write_text(json.dumps(ds))
    shutil.copy(C.ROOT / "eval" / "history_quote.json", out_dirs / "eval")
    for name in ("DATA", "RAW", "GEO"):                         # the report must not need alerts/data
        monkeypatch.setattr(C, name, out_dirs / "no_data")
    text = R.build()
    assert "## Summary" in text and "\u2014" not in text
    # the sensor counts are what the history download returned, from dataset_summary.json
    assert (f"; that returned history data for {C.HISTORY_START} to {C.HISTORY_END}: "
            f"**{ds['dallas_county_sensors_with_any_row']}** (**{ds['dallas_county_sensors_with_valid_hours']}** with "
            f"at least one valid hour after cleaning); ") in text
    assert (f"; **{ds['sensors_with_any_row']}** returned history data for {C.HISTORY_START} to {C.HISTORY_END} "
            f"(**{ds['dallas_county_sensors_with_any_row']}** in Dallas County), and **{ds['sensors_with_valid_hours']}** "
            f"had at least one valid hour after cleaning (**{ds['dallas_county_sensors_with_valid_hours']}** in Dallas "
            f"County).") in text
    assert ds["weather_cells"] == 1 and "with hourly weather for 1 weather grid cell." in text
    assert "- Message test: **pending**" in text                 # no message_test.json yet
    (out_dirs / "eval" / "message_test.json").write_text(json.dumps(message_test_doc()))
    text = R.build()
    assert "- Message test: **183 of 195** messages that the model wrote passed every check (94%)" in text
    assert "  - API errors: **5** of the 200 requests failed before the model wrote anything" in text
    assert "Message test: **pending**" not in text and "\u2014" not in text


# ── The dataset summary ──────────────────────────────────────────────────────
def summarise_tiny(nc, county=None, cells=None, pm=None, raw=None):
    """dataset.summarise on a hand-made panel whose hours run from local noon on
    2025-12-31 (the last day of training) into the validation months: row 12 is
    local midnight on 2026-01-01."""
    import pandas as pd
    from alerts import dataset as D
    T, S = nc.shape
    times = pd.date_range(pd.Timestamp("2025-12-31 12:00", tz=C.LOCAL_TZ).tz_convert("UTC"), periods=T, freq="h")
    raw = np.ones((T, S)) if raw is None else raw
    no = np.zeros((T, S), dtype=bool)
    P = {"times": times, "ids": np.arange(1, S + 1, dtype=np.int64), "county": county or ["113"] * S,
         "cells": cells or ["c"] * S, "a": raw, "b": raw, "pm": nc.copy() if pm is None else pm, "nowcast": nc,
         "missing": ~np.isfinite(raw), "disagree": no, "above_range": no, "rh_fallback": no, "off_grid_rows": 0}
    weather = ("w_temp", "w_rh", "w_wind_speed", "w_wind_dir_sin", "w_precip", "w_blh")
    table = pd.DataFrame({"split": ["train", "validation"], "y1": [0.0, 1.0], **{k: [0.0, 0.0] for k in weather}})
    return D.summarise(P, table)


def test_the_committed_model_is_one_the_hourly_job_can_use():
    """alerts/models as committed: the hourly job's load_model reads it, its inputs are the ones
    alerts.features builds, in that order, the booster scores a row of them (missing values
    included), and the calibrator turns any score into a chance that never goes down as the
    score goes up."""
    import pandas as pd
    from alerts import features as F
    from alerts import run_hourly as RH
    meta, booster, cal = RH.load_model()
    assert meta["model"] == "forecast_v1" and 0 < meta["threshold"] < 1
    assert meta["features"] == list(F.FEATURES) == booster.feature_name()
    rows = pd.DataFrame(np.full((2, len(F.FEATURES)), np.nan), columns=list(F.FEATURES))
    rows.iloc[1] = 0.0
    scores = booster.predict(rows)
    assert scores.shape == (2,) and np.all((scores >= 0) & (scores <= 1))
    chances = cal.predict(np.linspace(0.0, 1.0, 201))
    assert np.all((chances >= 0) & (chances <= 1)) and np.all(np.diff(chances) >= 0)


def test_split_event_counts_never_restart_an_event_at_a_split_boundary():
    """Events are found on each sensor's whole series and counted in the split of their onset.
    Sensor 1's event is still going at local midnight on 2026-01-01, the first hour of the
    validation months; sensor 2's runs at 23:00 and 02:00 are 2 hours apart, so they are one
    event. Both began in training, so validation must not count them again."""
    nc = np.full((24, 2), 10.0)
    nc[10:15, 0] = 60.0                  # 22:00 to 02:00: level 2, so level 1 too
    nc[20:22, 0] = 40.0                  # 08:00 to 09:00 on Jan 1: an event of the validation months
    nc[11, 1] = nc[14, 1] = 40.0         # 23:00, then 02:00
    s = summarise_tiny(nc)
    tr, va = s["splits"]["train"], s["splits"]["validation"]
    assert (tr["level1_events_all_sensors"], va["level1_events_all_sensors"]) == (2, 1)
    assert (tr["level2_events_all_sensors"], va["level2_events_all_sensors"]) == (1, 0)
    assert s["held_out_sensors"] == []   # 20% of 2 sensors rounds to none, so every sensor is a training sensor
    assert (tr["level1_events_training_sensors"], va["level1_events_training_sensors"]) == (2, 1)
    assert (tr["level2_events_training_sensors"], va["level2_events_training_sensors"]) == (1, 0)
    wr = s["without_range_rule"]
    assert (wr["train_level1_events_training_sensors"], wr["train_level2_events_training_sensors"]) == (2, 1)


def test_summary_counts_sensors_with_readings_with_valid_hours_and_their_weather_cells():
    nc = np.full((24, 4), 10.0)
    raw, pm = np.ones((24, 4)), nc.copy()
    pm[:, 1] = np.nan                    # sensor 2 (Dallas County) reported, but no hour passed the cleaning rules
    raw[:, 3] = pm[:, 3] = np.nan        # sensor 4 (Dallas County) returned no reading
    s = summarise_tiny(nc, county=["113", "113", "439", "113"], cells=["a", "b", "c", "a"], pm=pm, raw=raw)
    assert (s["sensors_with_any_row"], s["dallas_county_sensors_with_any_row"]) == (3, 2)
    assert (s["sensors_with_valid_hours"], s["dallas_county_sensors_with_valid_hours"]) == (2, 1)
    assert s["weather_cells"] == 2       # cells a and c; sensor 2's cell b has no valid hour


# ── The message-test item of the report ──────────────────────────────────────
def message_test_doc(**changes):
    """A hand-made message_test.json in the shape python -m alerts.message_test
    writes it: 200 requests, 5 API errors, so the model wrote 195 messages, and
    183 of them passed (the other 12 failed for 13 reasons: one failed twice)."""
    doc = {"n": 200, "passed": 183, "failed": 17, "pass_rate": 0.915,
           "reasons": {"fk_grade": 9, "api_error": 5, "too_long": 2, "markup": 1, "invalid_json": 1},
           "reason_details": {"fk_grade:8.4": 5, "fk_grade:9.1": 4, "api_error:RateLimitError": 3,
                              "api_error:APITimeoutError": 2, "too_long:es:47": 2, "markup:en": 1, "invalid_json": 1},
           "by_kind": {}, "by_level": {}, "used": {"ai": 183, "template": 17},
           "api_errors": 5, "no_api_key": 0, "model_written": 195, "model_written_passed": 183,
           "model_written_pass_rate": 0.9385, "model": "claude-haiku-5-5", "models_served": ["claude-haiku-5-5"],
           "run_at_utc": "2026-12-20T18:00:00Z", "seed": 42, "cases_file": "alerts/eval/message_cases.json",
           "cases_available": 412, "unique_cases": 200}
    doc.update(changes)
    return doc


def report_lines(eval_dir, monkeypatch, doc):
    """The report's message-test lines, read from a message_test.json in a temp dir (None: no file)."""
    from alerts import report as R
    monkeypatch.setattr(C, "EVAL", eval_dir)
    if doc is not None:
        (eval_dir / "message_test.json").write_text(json.dumps(doc))
    return R.message_test_lines(R._load("message_test.json"))


def test_report_message_test_is_pending_without_the_file(tmp_path, monkeypatch):
    assert report_lines(tmp_path, monkeypatch, None) == [
        "- Message test: **pending** (needs ANTHROPIC_API_KEY; run `python -m alerts.message_test`, then rerun "
        "`python -m alerts.report`)."]


def test_report_counts_only_messages_the_model_wrote(tmp_path, monkeypatch):
    lines = report_lines(tmp_path, monkeypatch, message_test_doc())
    assert lines == [
        "- Message test: **183 of 195** messages that the model wrote passed every check (94%); failure reasons, "
        "as messages per reason (one message can fail more than one check): fk_grade 9, too_long 2, markup 1, "
        "invalid_json 1. Model: claude-haiku-5-5. Every message that failed a check was replaced by the fixed "
        "template.",
        "  - API errors: **5** of the 200 requests failed before the model wrote anything (RateLimitError 3, "
        "APITimeoutError 2); those alerts used the fixed template and are not in the pass count.",
        "  > Sentence: \"Of 195 alert messages Claude wrote for real test-period alerts, 183 (94%) passed every "
        "automatic check; a fixed template replaced the 12 that failed.\"",
    ]


def test_report_numbers_follow_the_file(tmp_path, monkeypatch):
    doc = message_test_doc(n=150, passed=141, failed=9, reasons={"too_long": 9}, reason_details={"too_long:es:50": 9},
                           api_errors=0, model_written=150, model_written_passed=141, model_written_pass_rate=0.94)
    lines = report_lines(tmp_path, monkeypatch, doc)
    assert lines[0].startswith("- Message test: **141 of 150** messages that the model wrote passed every check "
                               "(94%); failure reasons")
    assert "too_long 9." in lines[0] and not any("API errors" in line for line in lines)
    assert lines[-1].endswith("141 (94%) passed every automatic check; a fixed template replaced the 9 that failed.\"")


def test_report_when_every_message_passed(tmp_path, monkeypatch):
    doc = message_test_doc(n=200, passed=200, failed=0, reasons={}, reason_details={}, api_errors=0,
                           model_written=200, model_written_passed=200, model_written_pass_rate=1.0)
    lines = report_lines(tmp_path, monkeypatch, doc)
    assert lines[0] == ("- Message test: **200 of 200** messages that the model wrote passed every check (100%); "
                        "no message failed a check. Model: claude-haiku-5-5.")
    assert lines[1] == ("  > Sentence: \"Of 200 alert messages Claude wrote for real test-period alerts, 200 (100%) "
                        "passed every automatic check.\"")


def test_report_never_rounds_one_failure_up_to_100_percent(tmp_path, monkeypatch):
    """199 of 200 is 99.5%: "(100%)" next to "replaced the 1 that failed" would contradict itself."""
    doc = message_test_doc(n=200, passed=199, failed=1, reasons={"fk_grade": 1}, reason_details={"fk_grade:8.2": 1},
                           api_errors=0, model_written=200, model_written_passed=199, model_written_pass_rate=0.995)
    lines = report_lines(tmp_path, monkeypatch, doc)
    assert lines[0].startswith("- Message test: **199 of 200** messages that the model wrote passed every check "
                               "(99.5%); failure reasons")
    assert lines[-1] == ("  > Sentence: \"Of 200 alert messages Claude wrote for real test-period alerts, 199 (99.5%) "
                         "passed every automatic check; a fixed template replaced the 1 that failed.\"")
    assert not any("100%" in line for line in lines)


@pytest.mark.parametrize("part,whole,text", [
    (183, 195, "94%"), (141, 150, "94%"), (200, 200, "100%"), (0, 200, "0%"), (199, 200, "99.5%"),
    (398, 399, "99.7%"), (9999, 10000, "99.99%"), (1, 200, "0.5%"), (1, 1000, "0.1%"), (0, 0, "n/a"),
])
def test_share_reads_as_all_or_none_only_when_it_is(part, whole, text):
    from alerts import report as R
    assert R.share(part, whole) == text


def test_report_when_the_model_wrote_nothing(tmp_path, monkeypatch):
    doc = message_test_doc(n=3, passed=0, failed=3, reasons={"api_error": 2, "no_api_key": 1},
                           reason_details={"api_error:APIConnectionError": 2, "no_api_key": 1}, api_errors=2,
                           no_api_key=1, model_written=0, model_written_passed=0, model_written_pass_rate=None)
    lines = report_lines(tmp_path, monkeypatch, doc)
    assert lines[0].startswith("- Message test: **no message written by the model**: none of the 3 requests got "
                               "a reply, so there is no pass count.")
    assert lines[1].startswith("  - API errors: **2** of the 3 requests failed before the model wrote anything "
                               "(APIConnectionError 2)")
    assert lines[2].startswith("  - Not sent: **1** of the 3 requests were not sent because ANTHROPIC_API_KEY")
    assert len(lines) == 3 and not any("Sentence" in line for line in lines)


# ── Method lines and the note on misses ──────────────────────────────────────
def method_result(**changes):
    r = {"events": 88, "hits": 81, "hits_lead_ge_1h": 29, "hit_rate": 81 / 88, "alerts_outside_events": 121,
         "false_alarm_share": 92 / 121, "median_lead_h": 0.0, "misses_warned_earlier": 7,
         "misses_warned_earlier_false_alarm": 5, "misses_warned_earlier_during_event": 2,
         "misses_warned_earlier_followed_by_onset": 0, "misses_warned_earlier_not_scored": 0}
    r.update(changes)
    return r


def early_counts(false_alarm=0, during_event=0, followed_by_onset=0, not_scored=0):
    """misses_warned_earlier and its split by how the early alert was scored."""
    return {"misses_warned_earlier": false_alarm + during_event + followed_by_onset + not_scored,
            "misses_warned_earlier_false_alarm": false_alarm, "misses_warned_earlier_during_event": during_event,
            "misses_warned_earlier_followed_by_onset": followed_by_onset,
            "misses_warned_earlier_not_scored": not_scored}


def test_method_line_with_false_alarms():
    from alerts import report as R
    text = R.method_stats(method_result())
    assert text.startswith("hit rate 92% (81 of 88 events, 29 of them at least 1 hour before onset); "
                           "false alarms 76% of 121 alerts outside events; median lead time 0 h")


@pytest.mark.parametrize("events, outside, note", [
    (88, 121, ""),
    (13, 121, " **Rests on only 13 events: treat it as rough.**"),
    (88, 29, " **The false-alarm share rests on only 29 alerts: treat it as rough.**"),
    (13, 18, " **Rests on only 13 events (and its false-alarm share on only 18 alerts): treat it as rough.**"),
    (13, 1, " **Rests on only 13 events (and its false-alarm share on only 1 alert): treat it as rough.**"),
    (13, 0, " **Rests on only 13 events: treat it as rough.**"),           # no alerts outside events: no share
])
def test_method_line_cautions_for_few_events_and_few_alerts(events, outside, note):
    from alerts import report as R
    text = R.method_stats(method_result(events=events, hits=min(81, events), hit_rate=min(81, events) / events,
                                        alerts_outside_events=outside,
                                        false_alarm_share=(outside // 2) / outside if outside else None))
    assert text.endswith("median lead time 0 h." + note)


def test_a_zero_width_interval_is_flagged_as_saying_nothing_about_the_uncertainty():
    from alerts import report as R
    assert R.ci([1.0, 1.0]) == " (95% CI 100% to 100%: zero width, so the bootstrap could not measure its uncertainty)"
    assert R.ci([0.0, 0.0]).startswith(" (95% CI 0% to 0%: zero width")
    assert R.ci([0.62, 1.0]) == " (95% CI 62% to 100%)" and R.ci(None) == ""
    text = R.method_stats(method_result(events=38, hits=36, hit_rate=36 / 38, alerts_outside_events=7,
                                        false_alarm_share=1.0, ci95={"false_alarm_share": [1.0, 1.0]}))
    assert ("false alarms 100% (95% CI 100% to 100%: zero width, so the bootstrap could not measure its "
            "uncertainty) of 7 alerts outside events") in text
    assert text.endswith(" **The false-alarm share rests on only 7 alerts: treat it as rough.**")


def test_method_line_when_the_method_never_alerted_outside_an_event():
    from alerts import report as R
    text = R.method_stats(method_result(hits=86, hits_lead_ge_1h=0, hit_rate=86 / 88, alerts_outside_events=0,
                                        false_alarm_share=None))
    assert "; no false alarms (it never alerted outside an event); median lead time 0 h" in text
    assert "false alarms no" not in text


def test_misses_note_on_the_test_results():
    """The test period's 7 misses: 5 early alerts were false alarms, 2 came during an earlier event."""
    from alerts import report as R
    assert R.misses_note(method_result()) == (
        "- Note on the definitions: All 7 of our misses had an alert 4 or 5 hours before onset; the 6-hour cooldown "
        "then blocked a second alert inside the 3-hour window, so the definition counts them as misses. 5 of those "
        "early alerts were also counted as false alarms; the other 2 came during an earlier event at the same sensor.")


@pytest.mark.parametrize("early,hits,start,counted", [
    (7, 81, "All 7 of our misses had", "them as misses."),
    (5, 81, "5 of our 7 misses had", "them as misses."),
    (1, 81, "1 of our 7 misses had", "it as a miss."),
    (1, 87, "Our only miss had", "it as a miss."),
    (2, 86, "Both of our misses had", "them as misses."),
])
def test_misses_note_reads_right_for_any_count(early, hits, start, counted):
    from alerts import report as R
    note = R.misses_note(method_result(hits=hits, **early_counts(false_alarm=early)))
    assert note.startswith("- Note on the definitions: " + start + " an alert 4 or 5 hours before onset; the 6-hour")
    assert ("so the definition counts " + counted + " ") in note


DURING = "came during an earlier event at the same sensor"
ANOTHER = "came 1 to 3 hours before another event began at the same sensor"
BEFORE = "came before the test period began (alerts before it are not scored)"


@pytest.mark.parametrize("counts,sentence", [
    # all of them false alarms
    (dict(false_alarm=1), "The early alert was also counted as a false alarm."),
    (dict(false_alarm=2), "Both early alerts were also counted as false alarms."),
    (dict(false_alarm=7), "All 7 early alerts were also counted as false alarms."),
    # none of them
    (dict(during_event=1), f"The early alert was not counted as a false alarm: it {DURING}."),
    (dict(followed_by_onset=1), f"The early alert was not counted as a false alarm: it {ANOTHER} (a hit for that "
                                f"event)."),
    (dict(not_scored=1), f"The early alert was not counted as a false alarm: it {BEFORE}."),
    (dict(during_event=2), f"Neither early alert was counted as a false alarm: both {DURING}."),
    (dict(during_event=1, followed_by_onset=1), f"Neither early alert was counted as a false alarm: one {DURING} and "
                                                f"the other {ANOTHER} (a hit for that event)."),
    (dict(followed_by_onset=3), f"None of those early alerts was counted as a false alarm: all 3 {ANOTHER} (hits for "
                                f"those events)."),
    (dict(during_event=2, not_scored=1), f"None of those early alerts was counted as a false alarm: 2 {DURING} and "
                                         f"1 {BEFORE}."),
    # some of them
    (dict(false_alarm=5, during_event=2), f"5 of those early alerts were also counted as false alarms; the other 2 "
                                          f"{DURING}."),
    (dict(false_alarm=6, during_event=1), f"6 of those early alerts were also counted as false alarms; the other one "
                                          f"{DURING}."),
    (dict(false_alarm=1, followed_by_onset=1), f"1 of those early alerts was also counted as a false alarm; the other "
                                               f"one {ANOTHER} (a hit for that event)."),
    (dict(false_alarm=5, during_event=1, not_scored=1), f"5 of those early alerts were also counted as false alarms; of "
                                                        f"the other 2, one {DURING} and the other {BEFORE}."),
    (dict(false_alarm=1, during_event=2, followed_by_onset=1, not_scored=1),
     f"1 of those early alerts was also counted as a false alarm; of the other 4, 2 {DURING}, 1 {ANOTHER} (a hit for "
     f"that event) and 1 {BEFORE}."),
])
def test_misses_note_says_how_the_early_alerts_were_scored(counts, sentence):
    from alerts import report as R
    c = early_counts(**counts)
    note = R.misses_note(method_result(hits=88 - c["misses_warned_earlier"], **c))
    assert note.endswith("so the definition counts " + ("it as a miss. " if c["misses_warned_earlier"] == 1 else
                                                        "them as misses. ") + sentence)
    assert "\u2014" not in note and "\u2013" not in note


def test_misses_note_refuses_early_alert_counts_that_do_not_add_up():
    from alerts import report as R
    with pytest.raises(ValueError):
        R.misses_note(method_result(misses_warned_earlier_during_event=1))


def test_no_misses_note_without_early_warnings():
    from alerts import report as R
    assert R.misses_note(method_result(**early_counts())) is None
    assert R.misses_note(method_result(hits=88, **early_counts())) is None


def test_fairness_line_counts_the_sensors_that_had_events():
    from alerts import report as R
    half = {"hit_rate": 50 / 54, "ci95": {"hit_rate": [0.86, 0.983]}, "events": 54, "sensors": 39,
            "sensors_with_events": 18}
    fa = {"median_income": 109720.0, "sensors_with_income": 79, "source": "TIGERweb and ACS",
          "lower_income_half": half,
          "upper_income_half": {**half, "hit_rate": 1.0, "ci95": None, "events": 1, "sensors": 40,
                                "sensors_with_events": 1}}
    assert R.fairness_line(fa) == (
        "- Fairness (our method; sensors split at the median tract income of $109,720, 79 test sensors with an "
        "income): lower-income half hit rate **93%** (95% CI 86% to 98%), 54 events at 18 of its 39 sensors; "
        "upper-income half **100%**, 1 event at 1 of its 40 sensors. **Rests on only 1 event: treat it as rough.** "
        "Source: TIGERweb and ACS.")
    # a caution after the lower half ends its sentence: the upper half then starts a new one
    few_low = {**fa, "lower_income_half": {**half, "hit_rate": 0.8, "ci95": None, "events": 5, "sensors_with_events": 3},
               "upper_income_half": half}
    assert R.fairness_line(few_low) == (
        "- Fairness (our method; sensors split at the median tract income of $109,720, 79 test sensors with an "
        "income): lower-income half hit rate **80%**, 5 events at 3 of its 39 sensors. **Rests on only 5 events: "
        "treat it as rough.** Upper-income half **93%** (95% CI 86% to 98%), 54 events at 18 of its 39 sensors. "
        "Source: TIGERweb and ACS.")


# ── The report's sentences ───────────────────────────────────────────────────
def _method(hits, events, ahead, lead, outside, fa_share):
    return {"hits": hits, "events": events, "hit_rate": hits / events, "hits_lead_ge_1h": ahead,
            "median_lead_h": lead, "alerts_outside_events": outside, "false_alarm_share": fa_share}


def test_feature_words_names_every_model_input_in_plain_words():
    from alerts import features as F
    for name in F.FEATURES:
        words = R.feature_words(name)
        assert words != name and "_" not in words, name          # every input has plain words
    assert R.feature_words("pm_lag1") == "the reading an hour earlier"
    assert R.feature_words("pm_lag11") == "the reading 11 hours earlier"
    assert R.feature_words("pm_lag0") == "the sensor's latest hourly reading"
    assert R.feature_words("brand_new_input") == "brand_new_input"   # unknown: its own name, never a wrong word


def test_the_shap_sentence_names_each_input_once_in_order():
    top = [{"feature": f} for f in ("hour_cos", "pm_lag1", "hour_sin", "w_wind_dir_sin", "w_wind_dir_cos")]
    assert R.shap_sentence(top) == ('  > Sentence: "The inputs that mattered most to the forecast were the time of '
                                    'day, the reading an hour earlier and the wind direction."')
    assert R.shap_sentence([{"feature": "w_temp"}]).endswith('were the temperature."')


def test_method_sentences_say_hits_lead_and_false_alarms():
    ours = _method(81, 88, 29, 0.0, 121, 0.76)
    assert R.method_sentence("Our method", ours) == (
        '    > Sentence: "Our method warned of 92% of events (81 of 88, 29 of them at least an hour ahead), with a '
        'median lead time of 0 hours; 76% of its 121 alerts outside an event were false alarms."')
    cur = _method(86, 88, 0, 0.0, 0, None)
    assert R.method_sentence("The current reading", cur).endswith(
        '(86 of 88, none of them an hour or more ahead), with a median lead time of 0 hours; it sent no alert '
        'outside an event, so it had no false alarms."')
    few = _method(11, 13, 5, 1.0, 18, 0.72)
    assert R.method_sentence("Held out", few, indent="").endswith(
        'with a median lead time of 1 hour; 72% of its 18 alerts outside an event were false alarms. This rests '
        'on only 13 events."')


def test_the_calibration_sentence_says_whether_the_band_is_in_line():
    def cal(rate, rows=116):
        return {"brier": 0.0017, "band_0_6_to_0_8": {"rows": rows, "observed_rate": rate}}
    assert "72% of the time (116 test hours), in line with the chance it gave; its Brier score was 0.0017" \
        in R.calibration_sentence(cal(0.7155))
    assert "(116 test hours), outside the chance it gave;" in R.calibration_sentence(cal(0.45))
    assert "(116 test hours), outside the chance it gave;" in R.calibration_sentence(cal(0.85))
    assert "(116 test hours), in line" in R.calibration_sentence(cal(0.6))
    assert "(0 test hours);" in R.calibration_sentence(cal(None, rows=0))


def test_the_fairness_sentence_compares_the_halves_by_their_intervals():
    def half(hits, events, c):
        return {**_method(hits, events, 0, 0.0, 1, 0.5), "ci95": {"hit_rate": c}}
    fa = {"median_income": 109720.0, "lower_income_half": half(50, 54, [0.86, 0.98]),
          "upper_income_half": half(31, 34, [0.84, 1.0])}
    text = R.fairness_sentence(fa)
    assert "in census tracts with a median household income below $109,720 (the middle value across the test " \
           "sensors), our method warned of 93% of 54 events; at those at or above it, 91% of 34 events, a " \
           "difference well within the uncertainty" in text
    assert "rough" not in text
    fa["upper_income_half"] = half(20, 34, [0.45, 0.75])        # 59%: outside the lower half's interval
    assert "a difference larger than the uncertainty" in R.fairness_sentence(fa)
    fa["upper_income_half"] = half(9, 10, [0.7, 1.0])           # few events in the upper half only
    assert R.fairness_sentence(fa).endswith(
        'difference well within the uncertainty (each rate lies inside the other\'s 95% confidence interval). The '
        'upper-income half rests on only 10 events, so treat its rate as rough."')
    fa["lower_income_half"] = half(20, 25, [0.6, 0.95])         # and in the lower half too
    assert R.fairness_sentence(fa).endswith('Both rest on few events, so treat them as rough."')
    fa["lower_income_half"] = half(50, 54, [0.86, 0.98])
    fa["upper_income_half"] = half(9, 10, [0.7, 1.0])


def test_the_fairness_sentence_does_not_compare_a_half_with_no_events():
    """A half with no events has no hit rate and no interval: the halves are not compared, and the
    caution, if any, is for the other half only."""
    def half(hits, events, c):
        return {**_method(hits, events, 0, 0.0, 1, 0.5), "ci95": {"hit_rate": c}}
    empty = {"hits": 0, "events": 0, "hit_rate": None, "hits_lead_ge_1h": None, "median_lead_h": None,
             "alerts_outside_events": 3, "false_alarm_share": 1.0, "ci95": {"hit_rate": None}}
    fa = {"median_income": 109720.0, "lower_income_half": half(50, 54, [0.86, 0.98]), "upper_income_half": empty}
    assert R.fairness_sentence(fa) == (
        '  > Sentence: "At the test sensors in census tracts with a median household income below $109,720 (the '
        'middle value across the test sensors), our method warned of 93% of 54 events; at those at or above it, '
        'there were no events, so the two halves cannot be compared."')
    fa = {"median_income": 109720.0, "lower_income_half": {**empty, "ci95": None},
          "upper_income_half": half(9, 10, [0.7, 1.0])}
    assert R.fairness_sentence(fa) == (
        '  > Sentence: "At the test sensors in census tracts with a median household income below $109,720 (the '
        'middle value across the test sensors), there were no events; at those at or above it, our method warned '
        'of 90% of 10 events, so the two halves cannot be compared. The upper-income half rests on only 10 events, '
        'so treat its rate as rough."')


def test_the_fairness_sentence_does_not_compare_by_an_interval_of_zero_width():
    """Every event in a half a hit gives that half an interval of zero width (100% to 100%): the
    bootstrap could not measure the rate's uncertainty, which does not make the rate sure. The
    other half's rate would lie outside it however close it was, so the halves are not compared."""
    def half(hits, events, c):
        return {**_method(hits, events, 0, 0.0, 1, 0.5), "ci95": {"hit_rate": c}}
    fa = {"median_income": 109720.0, "lower_income_half": half(50, 54, [0.86, 0.98]),
          "upper_income_half": half(10, 10, [1.0, 1.0])}
    text = R.fairness_sentence(fa)
    assert ("our method warned of 93% of 54 events; at those at or above it, 100% of 10 events, so the two halves "
            "cannot be compared (the upper-income half's 95% confidence interval has zero width: the bootstrap "
            "could not measure its uncertainty). The upper-income half rests on only 10 events, so treat its rate "
            "as rough.") in text
    assert "difference" not in text
    fa["lower_income_half"] = half(0, 12, [0.0, 0.0])
    assert ("0% of 12 events; at those at or above it, 100% of 10 events, so the two halves cannot be compared "
            "(both halves' 95% confidence intervals have zero width: the bootstrap could not measure their "
            "uncertainty). Both rest on few events") in R.fairness_sentence(fa)
    fa["lower_income_half"] = half(0, 12, [0.0, 0.0])
    fa["upper_income_half"] = half(31, 34, [0.84, 1.0])
    assert "(the lower-income half's 95% confidence interval has zero width" in R.fairness_sentence(fa)


def test_every_value_the_spec_asks_for_has_a_sentence():
    """Spec 1.10: each value comes with the sentence it goes into. The committed outputs are
    rebuilt (nothing is written) and every item that needs a sentence is followed by one."""
    text = R.build()
    lines = text.splitlines()
    sentence_after = {}
    for i, line in enumerate(lines):
        following = [l for l in lines[i + 1:] if l.strip()]
        # the next line, or for the level-2 decision the line after its result
        ahead = 2 if line.startswith("- Level-2 events in the training data:") else 1
        sentence_after[line] = any("> Sentence:" in l for l in following[:ahead])
    needs = ["- **Z, forecast alerts followed by unhealthy air:", "- Outdoor PurpleAir sensors registered in Dallas",
             "- Sensor-first radius:", "- Dallas County ZIP codes covered:", "- Dates (local):", "- Held-out sensors:",
             "- Data: **", "- Never-alerts accuracy:", "  - **Forecast + sensor-first rule (ours):**",
             "  - **Forecast alone:**", "  - **Current reading only:**", "- Calibration (test hours):",
             "- SHAP top 5 inputs", "- Fairness (our method;", "- **LightGBM regressor",
             "- Level-2 events in the training data:", "- Sensors behind the ZIP codes, by county:"]
    for start in needs:
        matching = [line for line in lines if line.startswith(start)]
        assert matching, start
        assert any(sentence_after[line] for line in matching), start
    learning = [line for line in lines if "years** of North Texas data combined" in line]
    assert len(learning) == 1 and sentence_after[learning[0]]
    assert all('"' in line and line.rstrip().endswith('"') for line in lines if "> Sentence:" in line)
    assert "\u2014" not in text and "\u2013" not in text


def test_the_sensors_by_county_are_counted_from_the_committed_files():
    """The county counts come from the hourly job's own choice of sensors; checked here against the
    ZIP index and sensor list read directly."""
    from alerts import run_hourly as RH
    zi = json.loads((C.STATIC / "zip_index.json").read_text())
    sens = {s["sensor_index"]: s for s in json.loads((C.STATIC / "sensors.json").read_text())["sensors"]}
    bc = R._sensors_by_county(zi)
    listed = {s for z in zi["zips"].values() for s in RH.zip_sensors(z)}
    assert bc["used"] == len(listed) == zi["counts"]["sensors_used"]
    assert bc["used_dallas"] == sum(sens[s]["county_fips"] == C.OPERATING_COUNTY for s in listed)
    assert bc["used_dallas"] + sum(n for _, n in bc["used_other_counties"]) == bc["used"]
    read = RH.fetch_set(RH.load_static())
    assert bc["read"] == len(read) and bc["read"] >= bc["used"]
    assert bc["read_dallas"] == sum(sens[s]["county_fips"] == C.OPERATING_COUNTY for s in read)
    outside = [zc for zc, z in zi["zips"].items()
               if all(sens[s]["county_fips"] != C.OPERATING_COUNTY for s in RH.zip_sensors(z))]
    assert bc["zips_outside_only"] == len(outside)
    text = R.build()
    assert (f"the hourly job reads **{bc['read']}** (**{bc['read_dallas']}** in Dallas County). "
            f"**{bc['zips_outside_only']}** of the ZIP codes use only sensors outside Dallas County.") in text
    assert (f'Shared Skies Alerts reads {bc["read"]} public outdoor PurpleAir sensors in and around Dallas '
            f'County: ') in text


def test_the_orange_nowcast_hours_are_counted_out_of_the_hours_with_a_nowcast():
    """A NowCast also exists for a few hours without a valid reading of their own, so its orange
    hours are a share of the hours with a NowCast, not of the valid readings."""
    ds = json.loads((C.EVAL / "dataset_summary.json").read_text())
    text = R.build()
    assert (f"was at or above 35.5 µg/m³, where the air turns orange, in {ds['nowcast_hours_ge_35_5']:,} of them "
            f"({R.share(ds['nowcast_hours_ge_35_5'], ds['nowcast_hours'])}).") in text
    assert f"the NowCast, computed for {ds['nowcast_hours']:,} sensor-hours" in text
    assert "of those sensor-hours" not in text


@pytest.mark.parametrize("weak, words, left", [
    (0, "failed the cleaning rules, leaving **9**.", 9),
    (1, "failed the cleaning rules, and **1** because its hours mostly failed them when the air was not clean, "
        "leaving **8**.", 8),
    (3, "failed the cleaning rules, and **3** because their hours mostly failed them when the air was not clean, "
        "leaving **6**.", 6),
])
def test_the_report_counts_the_sensors_left_out_for_each_reason(monkeypatch, weak, words, left):
    monkeypatch.setattr(R, "_dallas_active", lambda zi: (11, 2, weak))
    text = R.build()
    assert words in text
    assert (f"({left} Dallas County sensors were reporting usable data when we checked in " in text
            or f"the {left} in the county that were reporting usable data when we checked in " in text)


def test_the_report_gives_the_check_of_the_broken_channel_rule():
    c = json.loads((C.EVAL / "sensor_rule_check.json").read_text())
    zi = json.loads((C.STATIC / "zip_index.json").read_text())
    new, old = c["rules"]["both_rules"], c["rules"]["every_hour_failed"]
    text = R.build()
    assert f"use none of **{len(zi['counts']['excluded_failed_when_not_clean'])}** sensors in the eight counties" in text
    added = (new["left_out_passed"] - old["left_out_passed"]) / (new["left_out_hours"] - old["left_out_hours"])
    assert (f"**{R.pct(added, 1)}** of such hours passed at the sensors this rule adds to those left out and "
            f"**{R.pct(new['kept_share_passed'], 1)}** at the ones kept ({R.pct(old['kept_share_passed'], 1)} without "
            f"this rule).") in text


def test_the_committed_report_is_what_the_files_give():
    """If this fails, a file the report reads has changed: run python -m alerts.report."""
    assert (C.EVAL / "REPORT_NUMBERS.md").read_text(encoding="utf-8") == R.build()


def test_the_y_line_says_when_the_warned_events_got_their_alert():
    assert R.lead_clause(29, 81) == ("; 29 of the 81 warned events got their alert at least 1 hour before onset, "
                                     "the rest in the onset hour.")
    assert R.lead_clause(81, 81) == "; all 81 warned events got their alert at least 1 hour before onset."
    assert R.lead_clause(0, 81) == "; all 81 warned events got their alert in the onset hour."
    assert R.lead_clause(1, 1) == "; the warned event got its alert at least 1 hour before onset."
    assert R.lead_clause(None, 81) == "."
    assert R.lead_clause(0, 0) == "."


def test_the_level2_misses_get_the_same_note_as_ours():
    s2 = {"events": 38, "hits": 36, "misses_warned_earlier": 2, "misses_warned_earlier_false_alarm": 0,
          "misses_warned_earlier_during_event": 2, "misses_warned_earlier_followed_by_onset": 0,
          "misses_warned_earlier_not_scored": 0}
    assert R.misses_note(s2, level2=True) == (
        "- Note on the definitions: Both level-2 misses had a level-2 alert 4 or 5 hours before onset; the 6-hour "
        "cooldown then blocked a second alert inside the 3-hour window, so the definition counts them as misses. "
        "Neither early alert was counted as a false alarm: both came during an earlier event at the same sensor.")
    s2["hits"] = 35                                                  # 3 misses, 2 of them warned earlier
    assert R.misses_note(s2, level2=True).startswith("- Note on the definitions: 2 of the 3 level-2 misses had a ")
    s2.update(hits=37, misses_warned_earlier=1, misses_warned_earlier_during_event=1)
    assert R.misses_note(s2, level2=True).startswith("- Note on the definitions: The only level-2 miss had a ")
    assert R.misses_note({**s2, "misses_warned_earlier": 0}, level2=True) is None


def _report_with(tmp_path, monkeypatch, edit):
    """R.build() on a copy of the committed outputs, after edit(file name, data) has changed them."""
    for attr in ("EVAL", "MODELS"):
        dest = tmp_path / attr.lower()
        dest.mkdir()
        for f in getattr(C, attr).glob("*.json"):
            data = json.loads(f.read_text())
            edit(f.name, data)
            (dest / f.name).write_text(json.dumps(data))
        monkeypatch.setattr(C, attr, dest)
    return R.build()


@pytest.mark.parametrize("ahead, median, phrase", [
    (29, 0.0, "events, most often in the hour the air turned orange (29 of 80 warnings came at least an hour ahead), "
              "and "),
    (39, 0.0, "most often in the hour the air turned orange (39 of 80 warnings"),
    (0, 0.0, "events, in the hour the air turned orange (none of its warnings came an hour or more ahead), and "),
    (40, 0.5, "events, a median of 0.5 hours before the air turned orange, and "),   # exactly half: not "most"
    (80, 2.0, "events, a median of 2 hours before the air turned orange, and "),
])
def test_the_summary_sentence_says_how_far_ahead_the_warnings_came(tmp_path, monkeypatch, ahead, median, phrase):
    def edit(name, d):
        if name == "evaluation.json":
            d["all_test_sensors"]["ours"].update(hits=80, hits_lead_ge_1h=ahead, median_lead_h=median)
    text = _report_with(tmp_path, monkeypatch, edit)
    summary = next(line for line in text.splitlines() if line.startswith('> Sentence: "In tests on data from '))
    assert phrase in summary
    assert ", months the model never saw, Shared Skies Alerts warned of " in summary


def test_the_report_reads_well_at_the_edges(tmp_path, monkeypatch):
    """Counts the committed data never reaches: no replay, one range-rule sensor, every warning
    ahead, and one level-2 miss whose early alert was a false alarm."""
    def edit(name, d):
        if name == "evaluation.json":
            d["replays"] = []
            d["all_test_sensors"]["ours"].update(hits_lead_ge_1h=d["all_test_sensors"]["ours"]["hits"],
                                                 median_lead_h=1.0)
            d["level2_sensor_first"].update(events=38, hits=37, misses_warned_earlier=1,
                                            misses_warned_earlier_false_alarm=1, misses_warned_earlier_during_event=0,
                                            misses_warned_earlier_followed_by_onset=0,
                                            misses_warned_earlier_not_scored=0)
        if name == "dataset_summary.json":
            d["dropped_above_range_sensors"] = 1
    text = _report_with(tmp_path, monkeypatch, edit)
    hits = json.loads((C.EVAL / "evaluation.json").read_text())["all_test_sensors"]["ours"]["hits"]
    assert "- Replays for the video: none." in text
    assert ("  - No test-period event at Dallas County sensors met the replay rule (our method warned of the "
            "event, with its alert 1 to 3 hours before onset), so there are no replays.") in text
    assert "Only **0**" not in text and "These times are the start of each hour" not in text
    assert "DIFFERENCES_FROM_SPEC.md) at 1 sensor.\n" in text
    assert f"; all {hits} warned events got their alert at least 1 hour before onset.\n" in text
    assert "the rest in the onset hour" not in text
    assert ("- Note on the definitions: The only level-2 miss had a level-2 alert 4 or 5 hours before onset; "
            "the 6-hour cooldown then blocked a second alert inside the 3-hour window, so the definition counts it "
            "as a miss. The early alert was also counted as a false alarm.\n") in text


def test_an_improving_case_has_the_episodes_highest_level_and_the_live_since_time(tmp_path, monkeypatch):
    """Two alerts of one episode (orange, then red) lead to the same improving hour: the message
    test gets that note once, at red, the episode's highest level, and its since time is the end of
    the first clean hour, as the live job states it (run_hourly.improving_due)."""
    import pandas as pd
    from alerts import evaluate as EV
    monkeypatch.setattr(C, "EVAL", tmp_path)
    nc = np.array([[40.0], [42.0], [60.0], [10.0], [11.0], [12.0], [12.0], [12.0]])
    T = len(nc)
    P = {"times": pd.date_range("2026-07-10 05:00", periods=T, freq="h", tz="UTC"), "nowcast": nc,
         "lat": np.array([32.78]), "lon": np.array([-96.80]), "ids": np.array([555])}
    here = nc >= C.LEVEL1
    trig = {"_fc": np.zeros_like(here), "_here": here, "_nearby": np.zeros_like(here)}
    sim = {"ours": {"alert_rows": {0: [0, 2]}}}
    zip_index = {"zips": {"75201": {"label": "Downtown (75201)", "label_es": "el centro (75201)"}}}
    out = EV.message_cases(P, sim, trig, np.full(nc.shape, np.nan), ["75201"], zip_index, t_lo=0)
    cases = json.loads((tmp_path / "message_cases.json").read_text())["cases"]
    assert [(c["kind"], c["level"]) for c in cases] == [("sensor_first", "orange"), ("improving", "red"),
                                                       ("sensor_first", "red")]
    assert out["unique_cases"] == 3
    improving = cases[1]
    # clean hours start 08:00 and 09:00 UTC (03:00 and 04:00 in Dallas); the first ends at 04:00
    assert improving["since_local"] == "2026-07-10T04:00"
    assert improving["source"]["time_utc"] == "2026-07-10T09:00:00Z"
