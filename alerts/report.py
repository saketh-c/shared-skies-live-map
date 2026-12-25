"""Write alerts/eval/REPORT_NUMBERS.md from the JSON files the pipeline wrote (spec 1.10).

    python -m alerts.report

Every number below is read from a file a script wrote; nothing is typed by
hand. Sources: alerts/eval/history_quote.json, dataset_summary.json,
training.json, evaluation.json, message_test.json (after the message test),
alerts/eval/sensor_rule_check.json, alerts/models/forecast_v1_meta.json,
alerts/static/zip_index.json and alerts/static/sensors.json. Nothing is read from alerts/data (gitignored), so
a checkout without it writes the same file. A missing source file stops the
report with an error, except message_test.json, without which the message test
is reported as pending, and sensor_rule_check.json, without which its item is
left out.
"""
from __future__ import annotations

import json
from datetime import date

from . import config as C
from . import message_test as MT

FEW_EVENTS = 30


def _load(name, folder=None):
    p = (folder or C.EVAL) / name
    return json.loads(p.read_text()) if p.exists() else None


def pct(x, digits=0):
    return "n/a" if x is None else f"{100 * x:.{digits}f}%"


def plural(n, word):
    """'1 event', '2 events'."""
    return f"{n} {word}{'' if n == 1 else 's'}"


def share(part, whole):
    """part of whole as a percentage: whole percents, with as many decimals
    (up to four) as it takes not to read as all or none when it is neither
    (199 of 200 is "99.5%", not "100%"; 1 of 200 is "0.5%", not "0%")."""
    if not whole:
        return "n/a"
    x = part / whole
    digits = 0
    while 0 < part < whole and digits < 4 and pct(x, digits) in (pct(0.0, digits), pct(1.0, digits)):
        digits += 1
    return pct(x, digits)


def ci(c, digits=0):
    """' (95% CI a% to b%)' for a share's interval, or nothing without one. An interval of zero
    width (as when every alert was a false alarm, or every event a hit) says so: the bootstrap
    could not measure that share's uncertainty, which is not the same as there being none."""
    if not c:
        return ""
    text = f" (95% CI {100 * c[0]:.{digits}f}% to {100 * c[1]:.{digits}f}%"
    if c[0] == c[1]:
        return text + ": zero width, so the bootstrap could not measure its uncertainty)"
    return text + ")"


def hours(x):
    return "n/a" if x is None else (f"{x:.0f}" if float(x).is_integer() else f"{x:.1f}")


def hours_words(x):
    """'1 hour', '2 hours', '1.5 hours' (or 'n/a')."""
    return "n/a" if x is None else f"{hours(x)} {'hour' if float(x) == 1 else 'hours'}"


def hours_ci(c):
    return "" if not c else f" (95% CI {hours(c[0])} to {hours(c[1])} h)"


def few(n):
    return f" **Rests on only {plural(n, 'event')}: treat it as rough.**" if n is not None and n < FEW_EVENTS else ""


def caution(r):
    """The caution for a method line: its rates rest on few events, or its false-alarm share on
    few alerts outside events (none when there were no such alerts: then there is no share), or
    both, in one note."""
    n_ev, n_al = r["events"], r["alerts_outside_events"]
    few_ev, few_al = n_ev is not None and n_ev < FEW_EVENTS, bool(n_al) and n_al < FEW_EVENTS
    if few_ev and few_al:
        return (f" **Rests on only {plural(n_ev, 'event')} (and its false-alarm share on only "
                f"{plural(n_al, 'alert')}): treat it as rough.**")
    if few_al:
        return f" **The false-alarm share rests on only {plural(n_al, 'alert')}: treat it as rough.**"
    return few(n_ev)


def sentence(text, indent="  "):
    """A report sentence, as the line that follows the item it belongs to."""
    return f'{indent}> Sentence: "{text}"'


def and_list(items):
    """'a', 'a and b', 'a, b and c'."""
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


# Plain words for the model's inputs (features.FEATURES), for the SHAP sentence. pm_lagK is
# handled by feature_words. Two inputs that say the same thing (the sine and cosine of the hour,
# or of the wind direction) get the same words, and the sentence names them once.
FEATURE_WORDS = {
    "pm_lag0": "the sensor's latest hourly reading",
    "nowcast": "the sensor's NowCast",
    "slope_3h": "the trend over the last 3 hours",
    "slope_6h": "the trend over the last 6 hours",
    "max_12h": "the highest reading in the last 12 hours",
    "std_6h": "how much the readings varied over the last 6 hours",
    "rh_sensor": "the sensor's humidity",
    "nbr2_mean": "the average reading of sensors within 2 km",
    "nbr2_max": "the highest reading within 2 km",
    "nbr2_count": "how many sensors within 2 km were reporting",
    "nbr2_change1h": "the one-hour change at sensors within 2 km",
    "nbr10_mean": "the average reading of sensors within 10 km",
    "nbr10_max": "the highest reading within 10 km",
    "nbr10_count": "how many sensors within 10 km were reporting",
    "nbr10_change1h": "the one-hour change at sensors within 10 km",
    "upwind_mean": "the average reading of upwind sensors",
    "w_temp": "the temperature",
    "w_rh": "the humidity in the weather data",
    "w_wind_speed": "the wind speed",
    "w_wind_dir_sin": "the wind direction",
    "w_wind_dir_cos": "the wind direction",
    "w_precip": "rain",
    "w_blh": "the height of the lowest, well-mixed layer of air (the boundary layer)",
    "hour_sin": "the time of day",
    "hour_cos": "the time of day",
    "day_of_week": "the day of the week",
    "month": "the month",
    "fireworks": "the fireworks-night flag",
}


def feature_words(name):
    """Plain words for one model input; pm_lagK is the reading K hours earlier. An input with no
    words here keeps its name, so a new input shows up as itself rather than wrongly."""
    if name.startswith("pm_lag") and name[6:].isdigit() and name != "pm_lag0":
        k = int(name[6:])
        return "the reading an hour earlier" if k == 1 else f"the reading {k} hours earlier"
    return FEATURE_WORDS.get(name, name)


def shap_sentence(top):
    """The SHAP sentence: the top inputs in plain words, each named once, in order."""
    words = list(dict.fromkeys(feature_words(t["feature"]) for t in top))
    return sentence(f"The inputs that mattered most to the forecast were {and_list(words)}.")


def warned(r, what="events"):
    """'warned of 92% of events (81 of 88, 29 of them at least an hour ahead)'."""
    ahead = r.get("hits_lead_ge_1h")
    lead = ("" if ahead is None else
            ", none of them an hour or more ahead" if ahead == 0 else
            f", {ahead} of them at least an hour ahead")
    return f"warned of {pct(r['hit_rate'])} of {what} ({r['hits']} of {r['events']}{lead})"


def false_alarm_words(r):
    """'76% of its 121 alerts outside an event were false alarms', or that there were none."""
    if not r["alerts_outside_events"]:
        return "it sent no alert outside an event, so it had no false alarms"
    return (f"{pct(r['false_alarm_share'])} of its {r['alerts_outside_events']:,} alerts outside an event were "
            f"false alarms")


def method_sentence(subject, r, indent="    "):
    """The sentence for one method line: its hit rate (and how many warnings came at least an hour
    ahead), its median lead time and its false alarms."""
    few_note = f" This rests on only {plural(r['events'], 'event')}." if r["events"] < FEW_EVENTS else ""
    return sentence(f"{subject} {warned(r)}, with a median lead time of {hours_words(r['median_lead_h'])}; "
                    f"{false_alarm_words(r)}.{few_note}", indent)


def calibration_sentence(cal):
    """The calibration sentence: the 0.6 to 0.8 band and the Brier score, saying whether the band's
    rate fell inside the band."""
    band = cal["band_0_6_to_0_8"]
    rate = band["observed_rate"]
    if rate is None or not band["rows"]:
        fit = ""
    elif 0.6 <= rate <= 0.8:
        fit = ", in line with the chance it gave"
    else:
        fit = ", outside the chance it gave"
    return sentence(f"When the model gave a 60 to 80% chance of orange air, orange air followed {pct(rate)} of "
                    f"the time ({band['rows']:,} test hours){fit}; its Brier score was {cal['brier']:.4f} (0 is "
                    f"perfect, and the score is small partly because orange air is rare).")


def fairness_sentence(fa):
    """The fairness sentence: the hit rate in each income half, with its events, and whether each
    half's rate lies inside the other's 95% confidence interval. A half with no events has no hit
    rate (and no interval), and an interval of zero width (as when every event in a half was a
    hit) means the bootstrap could not measure that rate's uncertainty, not that it has none: the
    other rate would lie outside it however close it was. In either case the halves are not
    compared. Each half with fewer than FEW_EVENTS events is called rough on its own; "Both" only
    when both are."""
    lo, hi = fa["lower_income_half"], fa["upper_income_half"]
    c_lo, c_hi = (lo.get("ci95") or {}).get("hit_rate"), (hi.get("ci95") or {}).get("hit_rate")
    r_lo, r_hi = lo["hit_rate"], hi["hit_rate"]
    zero = [name for name, c in (("lower-income", c_lo), ("upper-income", c_hi)) if c and c[0] == c[1]]
    if r_lo is None or r_hi is None or not c_lo or not c_hi:
        verdict = ", so the two halves cannot be compared"
    elif zero:
        which = ("both halves' 95% confidence intervals have zero width: the bootstrap could not measure "
                 "their uncertainty" if len(zero) == 2 else
                 f"the {zero[0]} half's 95% confidence interval has zero width: the bootstrap could not "
                 f"measure its uncertainty")
        verdict = f", so the two halves cannot be compared ({which})"
    elif c_lo[0] <= r_hi <= c_lo[1] and c_hi[0] <= r_lo <= c_hi[1]:
        verdict = (", a difference well within the uncertainty (each rate lies inside the other's 95% "
                   "confidence interval)")
    else:
        verdict = (", a difference larger than the uncertainty (a rate lies outside the other's 95% "
                   "confidence interval)")

    def part(h, lead):
        if h["hit_rate"] is None:
            return "there were no events"
        return f"{lead}{pct(h['hit_rate'])} of {plural(h['events'], 'event')}"

    rough_halves = [(name, h["events"]) for name, h in (("lower-income", lo), ("upper-income", hi))
                    if h["hit_rate"] is not None and h["events"] < FEW_EVENTS]
    if len(rough_halves) == 2:
        rough = " Both rest on few events, so treat them as rough."
    elif rough_halves:
        (name, n), = rough_halves
        rough = f" The {name} half rests on only {plural(n, 'event')}, so treat its rate as rough."
    else:
        rough = ""
    warned_of = "our method warned of "
    return sentence(f"At the test sensors in census tracts with a median household income below "
                    f"${fa['median_income']:,.0f} (the middle value across the test sensors), "
                    f"{part(lo, warned_of)}; at those at or above it, "
                    f"{part(hi, '' if r_lo is not None else warned_of)}{verdict}.{rough}")


def method_stats(r):
    c = r.get("ci95") or {}
    fa = ("no false alarms (it never alerted outside an event)" if r["alerts_outside_events"] == 0 else
          f"false alarms {pct(r['false_alarm_share'])}{ci(c.get('false_alarm_share'))} of "
          f"{r['alerts_outside_events']:,} alerts outside events")
    ahead = r.get("hits_lead_ge_1h")
    ahead = "" if ahead is None else f", {ahead} of them at least 1 hour before onset"
    return (f"hit rate {pct(r['hit_rate'])}{ci(c.get('hit_rate'))} ({r['hits']} of {r['events']} events{ahead}); "
            f"{fa}; median lead time {hours(r['median_lead_h'])} h{hours_ci(c.get('median_lead_h'))}."
            f"{caution(r)}")


# Why the early alert behind a warned-earlier miss was not a false alarm (the kinds
# events.score_sensor gives it), as what n such alerts did.
NOT_FALSE_ALARM = {
    "during_event": lambda n: "came during an earlier event at the same sensor",
    "followed_by_onset": lambda n: (f"came 1 to {C.HORIZON_H} hours before another event began at the same sensor "
                                    f"({'a hit for that event' if n == 1 else 'hits for those events'})"),
    "not_scored": lambda n: "came before the test period began (alerts before it are not scored)",
}


def lead_clause(ahead, hits):
    """The end of the Y line: how many warned events got their alert at least an hour before onset."""
    if ahead is None or not hits:
        return "."
    every = "; the warned event got its alert" if hits == 1 else f"; all {hits} warned events got their alert"
    if ahead == hits:
        return every + " at least 1 hour before onset."
    if ahead == 0:
        return every + " in the onset hour."
    return f"; {ahead} of the {hits} warned events got their alert at least 1 hour before onset, the rest in the onset hour."


def misses_note(r, level2=False):
    """The note on misses that were warned 4 or 5 hours before onset (by our method, or by the
    level-2 rule when level2 is set), or None if there are none. It ends with how those early
    alerts were scored: as false alarms, or why not."""
    early, misses = r.get("misses_warned_earlier") or 0, r["events"] - r["hits"]
    if not early:
        return None
    if level2:
        whole = {1: "The only level-2 miss", 2: "Both level-2 misses"}.get(misses, f"All {misses} level-2 misses")
        some = f"{early} of the {misses} level-2 misses"
    else:
        whole = {1: "Our only miss", 2: "Both of our misses"}.get(misses, f"All {misses} of our misses")
        some = f"{early} of our {misses} misses"
    who = whole if early == misses else some
    counted = "it as a miss" if early == 1 else "them as misses"
    return (f"- Note on the definitions: {who} had {'a level-2 alert' if level2 else 'an alert'} 4 or 5 hours "
            f"before onset; the {C.COOLDOWN_H}-hour cooldown then blocked a second alert inside the 3-hour window, "
            f"so the definition counts {counted}. " + early_alerts_scored(r, early))


def early_alerts_scored(r, n):
    """How the n early alerts behind warned-earlier misses were scored, from the
    misses_warned_earlier_<kind> counts that events.summarise writes."""
    fa = r["misses_warned_earlier_false_alarm"]
    other = {k: r[f"misses_warned_earlier_{k}"] for k in NOT_FALSE_ALARM}
    if fa + sum(other.values()) != n:
        raise ValueError(f"the early alerts of the warned-earlier misses add up to {fa + sum(other.values())}, not {n}")
    other = {k: v for k, v in other.items() if v}
    rest = n - fa
    if fa == n:
        return {1: "The early alert was also counted as a false alarm.",
                2: "Both early alerts were also counted as false alarms."}.get(
            n, f"All {n} early alerts were also counted as false alarms.")
    none = "Neither early alert was" if n == 2 else "None of those early alerts was"   # "neither" for two
    if len(other) == 1:
        (kind, _), = other.items()
        what = NOT_FALSE_ALARM[kind](rest)
        if fa == 0:
            if n == 1:
                return f"The early alert was not counted as a false alarm: it {what}."
            return f"{none} counted as a false alarm: {'both' if n == 2 else f'all {n}'} {what}."
        lead = f"the other {'one' if rest == 1 else rest} {what}"
    else:
        if rest == 2:                                    # one alert of each of two kinds
            (first, _), (second, _) = other.items()
            listed = f"one {NOT_FALSE_ALARM[first](1)} and the other {NOT_FALSE_ALARM[second](1)}"
        else:
            parts = [f"{v} {NOT_FALSE_ALARM[k](v)}" for k, v in other.items()]
            listed = ", ".join(parts[:-1]) + " and " + parts[-1]
        if fa == 0:
            return f"{none} counted as a false alarm: {listed}."
        lead = f"of the other {rest}, {listed}"
    return (f"{fa} of those early alerts {'was' if fa == 1 else 'were'} also counted as "
            f"{'a false alarm' if fa == 1 else 'false alarms'}; {lead}.")


def fairness_line(fa):
    """The fairness item: hit rate, its interval and the events of each income half. When the
    lower half rests on few events, its caution ends that sentence and the upper half starts a new one."""
    def half(name, h):
        return (f"{name} **{pct(h['hit_rate'])}**{ci((h.get('ci95') or {}).get('hit_rate'))}, "
                f"{plural(h['events'], 'event')} at {h['sensors_with_events']} of its {plural(h['sensors'], 'sensor')}")
    lo, hi = fa["lower_income_half"], fa["upper_income_half"]
    caution = few(lo["events"])
    upper = f"; {half('upper-income half', hi)}" if not caution else f".{caution} {half('Upper-income half', hi)}"
    return (f"- Fairness (our method; sensors split at the median tract income of ${fa['median_income']:,.0f}, "
            f"{fa['sensors_with_income']} test sensors with an income): {half('lower-income half hit rate', lo)}"
            f"{upper}.{few(hi['events'])} Source: {fa['source']}.")


def method_line(name, r):
    return f"- **{name}:** " + method_stats(r)


def message_test_lines(mt) -> list[str]:
    """The message-test item of "How we tested it", from message_test.json
    (None before the test has run). The pass count is out of the messages the
    model actually wrote: a request that failed with an API error, or was not
    sent for want of a key, got no text from the model, so those requests are
    listed on their own and left out of the count."""
    if not mt or not mt.get("n"):
        return ["- Message test: **pending** (needs ANTHROPIC_API_KEY; run `python -m alerts.message_test`, then "
                "rerun `python -m alerts.report`)."]
    n, written, passed = mt["n"], mt["model_written"], mt["model_written_passed"]
    rate = share(passed, written)
    reasons = sorted(((k, v) for k, v in (mt.get("reasons") or {}).items() if k not in MT.NOT_WRITTEN),
                     key=lambda kv: -kv[1])
    errors = sorted(((k.split(":", 1)[-1], v) for k, v in (mt.get("reason_details") or {}).items()
                     if MT.reason_code(k) == "api_error"), key=lambda kv: -kv[1])
    lines = []
    if written:
        head = (f"- Message test: **{passed} of {written}** messages that the model wrote passed every check "
                f"({rate})")
        if passed < written:
            lines.append(f"{head}; failure reasons, as messages per reason (one message can fail more than one "
                         f"check): {', '.join(f'{k} {v}' for k, v in reasons) or 'none'}. Model: {mt['model']}. "
                         f"Every message that failed a check was replaced by the fixed template.")
        else:
            lines.append(f"{head}; no message failed a check. Model: {mt['model']}.")
    else:
        lines.append(f"- Message test: **no message written by the model**: none of the {n} requests got a reply, so "
                     f"there is no pass count. Run `python -m alerts.message_test` again, then rerun "
                     f"`python -m alerts.report`.")
    if mt["api_errors"]:
        detail = f" ({', '.join(f'{k} {v}' for k, v in errors)})" if errors else ""
        lines.append(f"  - API errors: **{mt['api_errors']}** of the {n} requests failed before the model wrote "
                     f"anything{detail}; those alerts used the fixed template and are not in the pass count.")
    if mt["no_api_key"]:
        lines.append(f"  - Not sent: **{mt['no_api_key']}** of the {n} requests were not sent because "
                     f"ANTHROPIC_API_KEY was not set; those alerts used the fixed template and are not in the pass "
                     f"count.")
    if written:
        rest = f"; a fixed template replaced the {written - passed} that failed" if passed < written else ""
        lines.append(f"  > Sentence: \"Of {written} alert messages Claude wrote for real test-period alerts, {passed} "
                     f"({rate}) passed every automatic check{rest}.\"")
    return lines


def build() -> str:
    q = _load("history_quote.json")
    ds = _load("dataset_summary.json")
    tr = _load("training.json")
    ev = _load("evaluation.json")
    mt = _load("message_test.json")
    meta = _load("forecast_v1_meta.json", C.MODELS)
    zi = json.loads((C.STATIC / "zip_index.json").read_text())
    a, h = ev["all_test_sensors"], ev["held_out_sensors"]
    ours, fc, cur = a["ours"], a["forecast"], a["current"]
    reg = a.get("regressor")
    thr = meta["threshold"]
    sp = C.SPLITS
    z = None if fc["false_alarm_share"] is None else 1 - fc["false_alarm_share"]
    d0, d1 = date.fromisoformat(C.HISTORY_START), date.fromisoformat(C.HISTORY_END)
    years = ((d1 - d0).days + 1) / 365.25
    L = []
    w = L.append
    w("# Shared Skies Alerts: numbers for the report")
    w("")
    w("Written by `python -m alerts.report` from the JSON files the pipeline wrote; nothing here is typed by hand. "
      "Each value the spec asks for comes with a sentence it can go into (the Notes at the end are background). "
      "Rates are shares of events (hit rate) or of alerts "
      "(false alarms); 95% confidence intervals come from a bootstrap that resamples whole days "
      f"({ours['ci95'].get('resamples', 'n/a')} resamples), because one smoke plume or one night of fireworks reaches "
      "many sensors at once.")
    w("")
    w("## Summary")
    w("")
    ahead = ours.get("hits_lead_ge_1h")
    w(f"- **X, hit rate (ours, all test sensors): {pct(ours['hit_rate'])}**{ci(ours['ci95'].get('hit_rate'))}, "
      f"{ours['hits']} of {ours['events']} events.{few(ours['events'])}")
    w(f"- **Y, median lead time: {hours_words(ours['median_lead_h'])}**{hours_ci(ours['ci95'].get('median_lead_h'))}"
      + lead_clause(ahead, ours["hits"]))
    w(f"- **Z, forecast alerts followed by unhealthy air: {pct(z)}** (100 minus the forecast-alone false-alarm share "
      f"of {pct(fc['false_alarm_share'])}, over {fc['alerts_outside_events']:,} forecast alerts issued outside events).")
    w("")
    # "a median of 0 hours before the air turned orange" would read as a warning ahead of time, so
    # when fewer than half of the warnings came ahead the sentence says so instead
    hits = ours["hits"]
    if not hits:
        when = ""
    elif ahead is not None and 2 * ahead < hits:
        when = (", in the hour the air turned orange (none of its warnings came an hour or more ahead)" if ahead == 0
                else f", most often in the hour the air turned orange ({ahead} of {hits} warnings came at least an "
                     f"hour ahead)")
    else:
        when = f", a median of {hours_words(ours['median_lead_h'])} before the air turned orange"
    w(f"> Sentence: \"In tests on data from {_months(sp['test'])}, months the model never saw, Shared Skies Alerts "
      f"warned of {pct(ours['hit_rate'])} of unhealthy-air events{when}, and {pct(z)} of the forecast alerts it "
      f"issued while the air was not already unhealthy were followed by unhealthy air within 3 hours.\"")
    w("")
    w("## How it works")
    w("")
    # history_quote.json gives the registered counts; how many sensors the history download actually
    # returned data for comes from dataset_summary.json (the quote's in-range counts were the download plan).
    active, failed, weak = _dallas_active(zi)
    usable = active - failed - weak
    weak_text = (f", and **{weak}** because {'its' if weak == 1 else 'their'} hours mostly failed them when the air was "
                 f"not clean" if weak else "")
    w(f"- Outdoor PurpleAir sensors registered in Dallas County: **{q['outdoor_sensors_in_dallas_county']}**; that "
      f"returned history data for {C.HISTORY_START} to {C.HISTORY_END}: **{ds['dallas_county_sensors_with_any_row']}** "
      f"(**{ds['dallas_county_sensors_with_valid_hours']}** with at least one valid hour after cleaning); reporting in "
      f"the 30 days before the sensor list was fetched ({q['sensor_list_fetched_at_utc'][:10]}): **{active}**, of which "
      f"**{failed}** {'was' if failed == 1 else 'were'} left out because every hour {'it' if failed == 1 else 'they'} "
      f"reported in the last 30 days of the history failed the cleaning rules{weak_text}, leaving **{usable}**.")
    fetched = date.fromisoformat(q["sensor_list_fetched_at_utc"][:10])
    bc = _sensors_by_county(zi)
    when = fetched.strftime("%B %Y")
    if bc["read_dallas"] == usable:
        where = (f"the {bc['read_dallas']} in the county that were reporting usable data when we checked in {when} "
                 f"({q['outdoor_sensors_in_dallas_county']} have been registered there) and "
                 f"{bc['read'] - bc['read_dallas']} in neighboring counties")
    else:
        where = (f"{bc['read_dallas']} of them in the county ({usable} Dallas County sensors were reporting "
                 f"usable data when we checked in {when}; {q['outdoor_sensors_in_dallas_county']} have been "
                 f"registered there)")
    w(f"  > Sentence: \"Every hour, Shared Skies Alerts reads {bc['read']} public outdoor PurpleAir sensors in and "
      f"around Dallas County: {where}.\"")
    w(f"- Alert threshold: **{pct(thr)}** chance of orange air (NowCast 35.5 µg/m³ or more) in the next 3 hours "
      f"(calibrated probability {thr:.3f}, chosen to maximise F2 on the validation months).")
    w(f"- Sensor-first radius: **{C.SENSOR_FIRST_KM:g} km**. Cooldown: **{C.COOLDOWN_H} hours** per ZIP and level, with "
      f"the exceptions in `DIFFERENCES_FROM_SPEC.md`, item 18 (the tests above use none of them).")
    w(f"  > Sentence: \"It sends an alert when the forecast chance of orange air in the next three hours reaches "
      f"{pct(thr)}, or at once when any sensor in or within {C.SENSOR_FIRST_KM:g} km of a ZIP code already reads "
      f"orange. After an alert it waits {C.COOLDOWN_H} hours before the ZIP code's next one, unless the air gets worse "
      f"than that alert said or turns bad again after the note that the alert is over.\"")
    zc = zi["counts"]
    w(f"- Dallas County ZIP codes covered: **{zc['zips']}**; with a working sensor inside or within {C.ZIP_BUFFER_KM:g} km: "
      f"**{zc['zips_with_sensor_inside_or_within_buffer']}**; the other **{zc['zips_using_nearest']}** use the nearest "
      f"working sensor, and **{zc['zips_with_distance_note']}** of those carry the distance note (that sensor more than "
      f"{C.DISTANCE_NOTE_KM:g} km away).")
    noted = zc["zips_with_distance_note"]
    far = (f"for all {noted} of them, so their emails say" if noted == zc["zips_using_nearest"] else
           f"for {noted} of them, and those emails say")
    w(sentence(f"Of Dallas County's {zc['zips']} ZIP codes, {zc['zips_with_sensor_inside_or_within_buffer']} have a "
               f"working sensor inside them or within {C.ZIP_BUFFER_KM:g} km; the other {zc['zips_using_nearest']} use the "
               f"nearest working sensor, which is more than {C.DISTANCE_NOTE_KM:g} km away {far} how far it is."))
    other = bc["used_other_counties"]
    n_other = sum(n for _, n in other)
    counties = "neighboring county" if len(other) == 1 else "neighboring counties"
    others = (f" and {n_other} in {len(other)} {counties} "
              f"({and_list(f'{n} in {name}' for name, n in other)})" if other else "")
    w(f"- Sensors behind the ZIP codes, by county: the {zc['zips']} ZIP codes use **{bc['used']}** sensors, "
      f"**{bc['used_dallas']}** in Dallas County{others}; with their "
      f"neighbors within {C.UPWIND_KM:g} km, which the forecast uses as inputs, the hourly job reads "
      f"**{bc['read']}** (**{bc['read_dallas']}** in Dallas County). **{bc['zips_outside_only']}** of the ZIP codes "
      f"use only sensors outside Dallas County.")
    w(sentence(f"Many of the nearest sensors are in neighboring counties: for {bc['zips_outside_only']} of Dallas "
               f"County's {zc['zips']} ZIP codes, every sensor the alerts use is outside the county."))
    if rc := _load("sensor_rule_check.json"):
        for line in rule_check_lines(rc, len(zc["excluded_failed_when_not_clean"])):
            w(line)
    w("")
    w("## How we tested it")
    w("")
    w(f"- Dates (local): training {sp['train'][0]} to {sp['train'][1]}; validation {sp['validation'][0]} to "
      f"{sp['validation'][1]}; test {sp['test'][0]} to {sp['test'][1]}. Each part has events: "
      + "; ".join(f"{k} {ds['splits'][k]['level1_events_all_sensors']:,}" for k in ("train", "validation", "test"))
      + " level-1 events (all sensors).")
    w(sentence(f"We trained the model on data from {_months(sp['train'])}, tuned it and chose its alert threshold on "
               f"{_months(sp['validation'])}, and tested it on {_months(sp['test'])}, months it never saw while it "
               f"was being built."))
    w(f"- Training area: **{q['outdoor_sensors_in_training_counties']}** outdoor PurpleAir sensors registered in "
      f"the eight North Texas counties (**{q['outdoor_sensors_in_dallas_county']}** in Dallas County), assigned to "
      f"counties by point in polygon against the 2020 Census TIGER boundaries; **{ds['sensors_with_any_row']}** "
      f"returned history data for {C.HISTORY_START} to {C.HISTORY_END} "
      f"(**{ds['dallas_county_sensors_with_any_row']}** in Dallas County), and **{ds['sensors_with_valid_hours']}** "
      f"had at least one valid hour after cleaning (**{ds['dallas_county_sensors_with_valid_hours']}** in Dallas "
      f"County).")
    w(f"- Held-out sensors: **{pct(ds['held_out_share'])}** of sensors (**{ds['held_out_count']}** of the "
      f"{ds['sensors_in_panel']} sensors with history rows), chosen by sensor with "
      f"seed {C.SEED}; never training targets, still used as neighbors. Test sensors (a valid NowCast in the test "
      f"period): {ev['test_sensors']} ({ev['test_sensors_held_out']} held out).")
    ho = h["ours"]
    w(sentence(f"To check that it works at sensors it was never trained to forecast, we held out "
               f"{pct(ds['held_out_share'])} of the sensors ({ds['held_out_count']} of "
               f"{ds['sensors_in_panel']}); at those sensors it warned of "
               f"{pct(ho['hit_rate'])} of unhealthy-air events ({ho['hits']} of {ho['events']}"
               + (", too few events to be sure" if ho["events"] < FEW_EVENTS else "") + ")."))
    w(f"- Data: **{ds['sensors_with_valid_hours']}** sensors, **{ds['sensor_hours_valid']:,}** valid sensor-hours after "
      f"cleaning; a NowCast for **{ds['nowcast_hours']:,}** sensor-hours (it also covers a few hours without a valid "
      f"reading of their own), **{ds['nowcast_hours_ge_35_5']:,}** of them at or above 35.5 µg/m³ "
      f"({ds['hourly_pm_hours_ge_35_5']:,} hourly values at or above 35.5).")
    w(sentence(f"After cleaning, the data held {ds['sensor_hours_valid']:,} hourly readings from "
               f"{ds['sensors_with_valid_hours']} sensors; the NowCast, computed for {ds['nowcast_hours']:,} "
               f"sensor-hours, was at or above 35.5 µg/m³, where the air turns orange, in "
               f"{ds['nowcast_hours_ge_35_5']:,} of them ({share(ds['nowcast_hours_ge_35_5'], ds['nowcast_hours'])})."))
    w(f"- Cleaning, of {ds['raw_sensor_hours']:,} sensor-hours with a reading: **{ds['dropped_missing_channel']:,}** "
      f"dropped for a missing channel, **{ds['dropped_ab_disagree']:,}** because the channels disagreed (the A/B rule), "
      f"and **{ds['dropped_above_range']:,}** more by the range rule (a channel above "
      f"{ds['range_rule_cf1_max']:,.0f} µg/m³; added to the spec's rules, see DIFFERENCES_FROM_SPEC.md) at "
      f"{plural(ds['dropped_above_range_sensors'], 'sensor')}.")
    wr = ds.get("without_range_rule")
    if wr:
        w(f"  - Why the range rule: with the spec's rules alone, the data would have had "
          f"**{wr['nowcast_hours_ge_55_5']:,}** sensor-hours with a NowCast at or above 55.5 µg/m³ instead of "
          f"**{ds['nowcast_hours_ge_55_5']:,}**, {wr['nowcast_hours_ge_55_5_at_range_rule_sensors']:,} of them at the "
          f"sensors the rule touched (sensors stuck at thousands of µg/m³ with both channels agreeing), and "
          f"{wr['train_level2_events_training_sensors']} level-2 training events instead of "
          f"{ds['splits']['train']['level2_events_training_sensors']}.")
    trap = ev["accuracy_trap"]
    w(f"- Never-alerts accuracy: **{pct(trap['never_alert_accuracy'], 1)}** of {trap['labeled_test_hours']:,} test "
      f"hours had no orange air in the next 3 hours.")
    w(f"  > Sentence: \"Because unhealthy air is rare, a model that never alerts would be right "
      f"{pct(trap['never_alert_accuracy'], 1)} of the time, so we report hit rate and false alarms instead of accuracy.\"")
    w("- Methods on all test sensors (hit = an alert in the 3 hours before onset or at onset; false alarm = an alert "
      "issued outside an event with no onset in the next 3 hours; lead time = onset minus the first alert in that "
      "window):")
    w("  " + method_line("Forecast + sensor-first rule (ours)", ours))
    w(method_sentence("Our method (the forecast plus the sensor-first rule)", ours))
    w("  " + method_line("Forecast alone", fc))
    w(method_sentence("The forecast alone", fc))
    w("  " + method_line("Current reading only", cur))
    w(method_sentence("Alerting on the current reading alone", cur))
    w("  - **Nearest official monitor:** not run (optional; see DIFFERENCES_FROM_SPEC.md).")
    w("- Held-out sensors only:")
    for k, name in (("ours", "Forecast + sensor-first rule (ours)"), ("forecast", "Forecast alone"),
                    ("current", "Current reading only")):
        w("  " + method_line(name, h[k]))
    note = misses_note(ours)
    if note:
        w(note)
    cal = ev["calibration"]
    band = cal["band_0_6_to_0_8"]
    w(f"- Calibration (test hours): Brier score **{cal['brier']:.4f}**; when the calibrated chance was 0.6 to 0.8, "
      f"orange air followed **{pct(band['observed_rate'])}** of the time ({band['rows']:,} hours). "
      f"Reliability curve: `alerts/eval/reliability.png`.")
    w(calibration_sentence(cal))
    if ev.get("shap"):
        top = ", ".join(f"{t['feature']} ({t['mean_abs_shap']:.3f})" for t in ev["shap"]["top5"])
        w(f"- SHAP top 5 inputs (mean |SHAP|, {ev['shap']['rows']:,} test hours): {top}. Chart: "
          f"`alerts/eval/shap_top5.png`.")
        w(shap_sentence(ev["shap"]["top5"]))
    for line in message_test_lines(mt):
        w(line)
    fa = ev.get("fairness")
    if fa:
        w(fairness_line(fa))
        w(fairness_sentence(fa))
    w("")
    w("## Learning Achievements")
    w("")
    w(f"- **{years:.1f} years** of North Texas data combined ({C.HISTORY_START} to {C.HISTORY_END}): "
      f"{ds['sensors_with_valid_hours']} sensors in eight counties, {ds['sensor_hours_valid']:,} sensor-hours, with "
      f"hourly weather for {plural(ds['weather_cells'], 'weather grid cell')}.")
    w(sentence(f"We combined {years:.1f} years of North Texas air data ({_months((C.HISTORY_START, C.HISTORY_END))}): "
               f"{ds['sensor_hours_valid']:,} hourly readings from {ds['sensors_with_valid_hours']} PurpleAir sensors "
               f"in eight counties, with hourly weather for {plural(ds['weather_cells'], 'weather grid cell')}."))
    w("")
    if reg:
        w("## Optional: exact-value regression")
        w("")
        w(method_line("LightGBM regressor of the max NowCast over the next 3 hours (alert at 35.5)", reg))
        w(method_sentence("A second model that predicts the highest NowCast of the next 3 hours, alerting when "
                          "it reaches 35.5 µg/m³,", reg, indent="  "))
        w("")
    w("## Level 2 (red, NowCast 55.5 or more)")
    w("")
    l2 = tr["level2"]
    w(f"- Level-2 events in the training data: {l2['training_events']} (threshold for a second model: "
      f"{l2['min_events']}). Decision: {l2['decision']}.")
    s2 = ev.get("level2_sensor_first")
    if s2:
        w("  " + method_line("Level 2 by the sensor-first rule", s2))
    if l2["training_events"] < l2["min_events"]:
        tail = (f"; on the test months that rule {warned(s2, 'red-level events')}" if s2 else "")
        w(sentence(f"The training data had {plural(l2['training_events'], 'red-level event')}, fewer than the "
                   f"{l2['min_events']} needed to train a second model, so red and purple alerts come only from "
                   f"current readings in or near a ZIP code (the sensor-first rule){tail}."))
    note2 = misses_note(s2, level2=True) if s2 else None
    if note2:
        w(note2)
    w("")
    w("## Notes")
    w("")
    w(f"- Model: LightGBM, {tr['level1']['chosen']['num_leaves']} leaves, learning rate "
      f"{tr['level1']['chosen']['learning_rate']}, min child samples {tr['level1']['chosen']['min_child_samples']}, "
      f"{tr['level1']['chosen']['best_iteration']} rounds (best validation average precision "
      f"{tr['level1']['chosen']['validation_ap']:.3f}); test average precision {ev['test_ap']:.3f}.")
    w(f"- Training rows: {tr['level1']['train_rows']:,} ({tr['level1']['train_positives']:,} positive); validation "
      f"rows {tr['level1']['validation_rows']:,} ({tr['level1']['validation_positives']:,} positive).")
    w("- Hour-level results at the threshold on the test hours: "
      f"precision {pct(ev['test_row_level_at_threshold']['precision'])}, recall "
      f"{pct(ev['test_row_level_at_threshold']['recall'])}.")
    dc = ev.get("dallas_county_sensors", {}).get("ours")
    if dc:
        w("- Dallas County sensors only (the operating area), our method: " + method_stats(dc))
    reps = ev.get("replays", [])
    w(f"- Replays for the video: " + (", ".join(f"`{r['event_id']}` ({r['place']}, onset in the hour starting "
                                                 f"{r['onset_local']}, first alert "
                                                 f"{r['lead_h']} h before onset by {r['first_alert_reason']})"
                                                 for r in reps) or "none") + ".")
    if reps:
        w("  - These times are the start of each hour. The replay player in the Alerts tab shows each hour at its "
          "end, when its reading was complete, so it shows each onset an hour later.")
    if not reps:
        w("  - No test-period event at Dallas County sensors met the replay rule (our method warned of the event, "
          f"with its alert 1 to {C.HORIZON_H} hours before onset), so there are no replays.")
    elif len(reps) < 3:
        w(f"  - Only **{len(reps)}** test-period {'event' if len(reps) == 1 else 'events'} at Dallas County sensors "
          f"met the replay rule (our method warned of the event, with its alert 1 to {C.HORIZON_H} hours before "
          f"onset), so there "
          f"{'is' if len(reps) == 1 else 'are'} {len(reps)} replay{'' if len(reps) == 1 else 's'}, not 3.")
    return "\n".join(L) + "\n"


def _months(rng):
    a, b = date.fromisoformat(rng[0]), date.fromisoformat(rng[1])
    if a.year == b.year:
        return f"{a.strftime('%B')} to {b.strftime('%B')} {b.year}"
    return f"{a.strftime('%B %Y')} to {b.strftime('%B %Y')}"


def rule_check_lines(rc: dict, left_out: int) -> list[str]:
    """The broken-channel rule of the ZIP index (alerts.zips.rule_check) and its sentence."""
    new, before = rc["rules"]["both_rules"], rc["rules"]["every_hour_failed"]
    added = (new["left_out_passed"] - before["left_out_passed"]) / (new["left_out_hours"] - before["left_out_hours"])
    return [
        f"- Sensors with a broken channel (`eval/sensor_rule_check.json`): the ZIP codes also use none of "
        f"**{left_out}** sensors in the eight counties whose hours mostly failed the cleaning rules when the air was "
        f"not clean (a channel at {rc['not_clean_cf1_ug_m3']:g} µg/m³ or more) in the last {rc['days_judged']} days of "
        f"the history. Tried on {rc['dates']} dates from {rc['first_date_local']} to {rc['last_date_local']}, judging "
        f"by the days before each date only: in the next {rc['days_ahead']} days, "
        f"**{pct(added, 1)}** of such hours passed at the sensors this rule adds to those left out and "
        f"**{pct(new['kept_share_passed'], 1)}** at the ones kept ({pct(before['kept_share_passed'], 1)} without this "
        f"rule).",
        sentence(f"We leave out sensors with a broken channel, which can look fine until the air gets worse: in "
                 f"{rc['dates']} monthly checks on past data, the sensors this rule finds passed our quality checks in "
                 f"only {pct(added)} of the hours of the next {rc['days_ahead']} days in which one of their two "
                 f"channels read {rc['not_clean_cf1_ug_m3']:g} µg/m³ or more, and the sensors we kept in "
                 f"{pct(new['kept_share_passed'])}."),
    ]


def _dallas_active(zi) -> tuple[int, int, int]:
    """(Dallas County sensors reporting in the 30 days before the sensor list was fetched, how many of
    them the ZIP index left out because every hour they reported late in the history failed cleaning, and
    how many because their hours mostly failed it when the air was not clean)."""
    sens = json.loads((C.STATIC / "sensors.json").read_text())
    from datetime import datetime
    fetched = int(datetime.fromisoformat(sens["fetched_at_utc"]).timestamp())
    cut = fetched - zi["rules"]["active_days"] * 86400
    active = {s["sensor_index"] for s in sens["sensors"]
              if s["county_fips"] == C.OPERATING_COUNTY and s.get("two_channel", True)
              and (s.get("last_seen") or 0) >= cut}
    failed, weak = ({int(k) for k in zi["counts"].get(f"excluded_{why}", {})}
                    for why in ("failed_cleaning", "failed_when_not_clean"))
    return len(active), len(active & failed), len(active & weak)


def _sensors_by_county(zi) -> dict:
    """What the hourly job reads, by county, from the committed static files and the job's own
    choice of sensors (run_hourly.core_sensors and fetch_set): "used" (the sensors the ZIP codes
    use) and "read" (those plus their neighbors, read every hour), each with how many are in Dallas
    County ("used_dallas", "read_dallas"); "used_other_counties", the other used sensors as
    [(county, count)], most first; and "zips_outside_only", the ZIP codes whose every sensor is
    outside Dallas County."""
    from collections import Counter
    from . import run_hourly as RH
    static = RH.load_static()
    sens = {s["sensor_index"]: s for s in json.loads((C.STATIC / "sensors.json").read_text())["sensors"]}

    def in_dallas(s):
        return sens[s]["county_fips"] == C.OPERATING_COUNTY

    used, read = RH.core_sensors(static), RH.fetch_set(static)
    other = Counter(sens[s]["county"] for s in used if not in_dallas(s))
    return {"used": len(used), "used_dallas": sum(map(in_dallas, used)),
            "read": len(read), "read_dallas": sum(map(in_dallas, read)),
            "used_other_counties": sorted(other.items(), key=lambda kv: (-kv[1], kv[0])),
            "zips_outside_only": sum(1 for z in zi["zips"].values()
                                     if not any(in_dallas(s) for s in RH.zip_sensors(z)))}


def main():
    text = build()
    (C.EVAL / "REPORT_NUMBERS.md").write_text(text)
    print(text)


if __name__ == "__main__":
    main()
