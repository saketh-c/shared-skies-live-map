"""Event, simulation and scoring definitions (spec 1.8)."""
import numpy as np

from alerts import events as E


def nc_with(high_hours, n=60):
    x = np.full(n, 10.0)
    x[list(high_hours)] = 40.0
    return x


def test_runs_merge_when_the_gap_is_two_hours_or_less():
    ev = E.find_events(nc_with([10, 11, 14, 15]))           # gap of 2 hours (12, 13): one event
    assert [(e["onset"], e["end"]) for e in ev] == [(10, 15)]
    ev = E.find_events(nc_with([10, 11, 15, 16]))           # gap of 3 hours: two events
    assert [(e["onset"], e["end"]) for e in ev] == [(10, 11), (15, 16)]


def test_missing_hours_are_not_high():
    x = nc_with([20, 21])
    x[22:30] = np.nan
    x[30] = 40.0
    assert [e["onset"] for e in E.find_events(x)] == [20, 30]


def test_cooldown_is_six_hours():
    trig = np.zeros(30, bool)
    trig[[2, 3, 7, 8, 14]] = True
    assert list(E.simulate(trig)) == [2, 8, 14]


def test_hits_leads_misses_and_false_alarms():
    events = E.find_events(nc_with([20, 21, 22]))
    s = E.score_sensor(events, np.array([17]), n_rows=60)          # 3 h before onset: hit, lead 3
    assert s["events"][0]["hit"] and s["events"][0]["lead"] == 3
    assert s["alerts"] == [{"t": 17, "during_event": False, "false_alarm": False}]
    s = E.score_sensor(events, np.array([20]), n_rows=60)          # at onset: hit, lead 0, during the event
    assert s["events"][0]["lead"] == 0 and s["alerts"][0]["during_event"]
    s = E.score_sensor(events, np.array([16]), n_rows=60)          # 4 h before: miss, warned earlier, false alarm
    assert not s["events"][0]["hit"] and s["events"][0]["warned_earlier"]
    assert s["alerts"][0]["false_alarm"] is True
    s = E.score_sensor(events, np.array([40]), n_rows=60)          # nothing follows: false alarm
    assert s["alerts"][0]["false_alarm"] is True
    s = E.score_sensor(events, np.array([58]), n_rows=60)          # lookahead past the data: not scored
    assert s["alerts"] == []


def test_a_warned_earlier_miss_records_how_its_early_alert_was_scored():
    def scored(high_hours, alerts, **period):
        s = E.score_sensor(E.find_events(nc_with(high_hours)), np.array(alerts), n_rows=60, **period)
        return {e["onset"]: (e["warned_earlier"], e["early_alert"]) for e in s["events"]}, s

    # 4 h before onset, nothing follows within 3 h: a false alarm
    ev, s = scored([20, 21, 22], [16])
    assert ev == {20: (True, "false_alarm")} and s["alerts"][0]["false_alarm"] is True
    # 5 h before onset, but during an earlier event (hours 10 to 15): not a false alarm, not in the share
    ev, s = scored([10, 11, 12, 13, 14, 15, 20, 21], [15])
    assert ev == {10: (False, None), 20: (True, "during_event")}
    assert s["alerts"] == [{"t": 15, "during_event": True, "false_alarm": None}]
    # 5 h before onset, and 1 h before a one-hour event at 16: a hit for that event
    ev, s = scored([16, 20, 21], [15])
    assert ev == {16: (False, None), 20: (True, "followed_by_onset")}
    assert s["alerts"][0]["false_alarm"] is False
    # issued before the scored period: not among the scored alerts at all
    ev, s = scored([20, 21], [15], t_lo=18, t_hi=60)
    assert ev == {20: (True, "not_scored")} and s["alerts"] == []
    # 5 h before onset with nothing else near: a false alarm too
    ev, s = scored([20, 21], [15])
    assert ev == {20: (True, "false_alarm")} and s["alerts"][0]["false_alarm"] is True
    # a hit, and a miss with no alert 4 or 5 h before onset, have no early alert
    assert scored([20, 21], [18])[0] == {20: (False, None)}
    assert scored([20, 21], [13])[0] == {20: (False, None)}
    # 6 h before onset: its cooldown is over at onset, so it blocked nothing (a plain miss)
    assert scored([20, 21], [14])[0] == {20: (False, None)}


def test_summary_counts_the_early_alerts_of_warned_earlier_misses_by_how_they_were_scored():
    kinds = ["false_alarm", "false_alarm", "during_event", "followed_by_onset", "not_scored", "false_alarm"]
    ev = [{"hit": False, "lead": None, "warned_earlier": True, "early_alert": k} for k in kinds]
    ev += [{"hit": False, "lead": None, "warned_earlier": False, "early_alert": None},
           {"hit": True, "lead": 1, "warned_earlier": False, "early_alert": None}]
    s = E.summarise(ev, [])
    assert s["misses_warned_earlier"] == 6
    assert (s["misses_warned_earlier_false_alarm"], s["misses_warned_earlier_during_event"],
            s["misses_warned_earlier_followed_by_onset"], s["misses_warned_earlier_not_scored"]) == (3, 1, 1, 1)
    assert sum(s[f"misses_warned_earlier_{k}"] for k in E.EARLY_ALERT_KINDS) == s["misses_warned_earlier"]


def test_only_events_and_alerts_inside_the_period_count():
    events = E.find_events(nc_with([5, 6, 30]))
    s = E.score_sensor(events, np.array([3, 27]), t_lo=10, t_hi=60, n_rows=60)
    assert [e["onset"] for e in s["events"]] == [30]
    assert [a["t"] for a in s["alerts"]] == [27]


def test_summary_and_bootstrap():
    ev = [{"hit": True, "lead": 2, "day": "a"}, {"hit": False, "lead": None, "day": "b"},
          {"hit": True, "lead": 0, "day": "b"}]
    al = [{"during_event": False, "false_alarm": True, "day": "a"},
          {"during_event": False, "false_alarm": False, "day": "b"}, {"during_event": True, "false_alarm": None, "day": "b"}]
    s = E.summarise(ev, al)
    assert s["hit_rate"] == 2 / 3 and s["median_lead_h"] == 1.0 and s["false_alarm_share"] == 0.5
    b = E.bootstrap(ev, al, n=200)
    assert b["unit"] == "local day" and b["days"] == 2 and 0 <= b["hit_rate"][0] <= b["hit_rate"][1] <= 1
