"""Write alerts/eval/REPORT_NUMBERS.md from the JSON files the pipeline wrote (spec 1.10).

    python -m alerts.report

Every number below is read from a file a script wrote; nothing is typed by
hand. Sources: alerts/eval/history_quote.json, dataset_summary.json,
training.json, evaluation.json, message_test.json (after the message test),
alerts/models/forecast_v1_meta.json and alerts/static/zip_index.json.
"""
from __future__ import annotations

import json
from datetime import date

from . import config as C

FEW_EVENTS = 30


def _load(name, folder=None):
    p = (folder or C.EVAL) / name
    return json.loads(p.read_text()) if p.exists() else None


def pct(x, digits=0):
    return "n/a" if x is None else f"{100 * x:.{digits}f}%"


def ci(c, digits=0):
    return "" if not c else f" (95% CI {100 * c[0]:.{digits}f}% to {100 * c[1]:.{digits}f}%)"


def hours(x):
    return "n/a" if x is None else (f"{x:.0f}" if float(x).is_integer() else f"{x:.1f}")


def hours_ci(c):
    return "" if not c else f" (95% CI {hours(c[0])} to {hours(c[1])} h)"


def few(n):
    return f" **Rests on only {n} events: treat it as rough.**" if n is not None and n < FEW_EVENTS else ""


def method_stats(r):
    c = r.get("ci95") or {}
    fa = ("no alerts outside events" if r["alerts_outside_events"] == 0 else
          f"{pct(r['false_alarm_share'])}{ci(c.get('false_alarm_share'))} of {r['alerts_outside_events']:,} alerts "
          f"outside events")
    return (f"hit rate {pct(r['hit_rate'])}{ci(c.get('hit_rate'))} ({r['hits']} of {r['events']} events); "
            f"false alarms {fa}; median lead time {hours(r['median_lead_h'])} h{hours_ci(c.get('median_lead_h'))}."
            f"{few(r['events'])}")


def method_line(name, r):
    return f"- **{name}:** " + method_stats(r)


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
      "Each item gives the number and a sentence it can go into. Rates are shares of events (hit rate) or of alerts "
      "(false alarms); 95% confidence intervals come from a bootstrap that resamples whole days "
      f"({ours['ci95'].get('resamples', 'n/a')} resamples), because one smoke plume or one night of fireworks reaches "
      "many sensors at once.")
    w("")
    w("## Summary")
    w("")
    w(f"- **X, hit rate (ours, all test sensors): {pct(ours['hit_rate'])}**{ci(ours['ci95'].get('hit_rate'))}, "
      f"{ours['hits']} of {ours['events']} events.{few(ours['events'])}")
    w(f"- **Y, median lead time: {hours(ours['median_lead_h'])} hours**{hours_ci(ours['ci95'].get('median_lead_h'))}.")
    w(f"- **Z, forecast alerts followed by unhealthy air: {pct(z)}** (100 minus the forecast-alone false-alarm share "
      f"of {pct(fc['false_alarm_share'])}, over {fc['alerts_outside_events']:,} forecast alerts issued outside events).")
    w("")
    w(f"> Sentence: \"In testing on {_months(sp['test'])} that the model never saw, Shared Skies Alerts warned of "
      f"{pct(ours['hit_rate'])} of unhealthy-air events, a median of {hours(ours['median_lead_h'])} hours before the "
      f"air turned orange, and {pct(z)} of its forecast alerts were followed by unhealthy air.\"")
    w("")
    w("## How it works")
    w("")
    hq = q["history"]
    w(f"- Outdoor PurpleAir sensors registered in Dallas County: **{q['outdoor_sensors_in_dallas_county']}**; with "
      f"data between {C.HISTORY_START} and {C.HISTORY_END}: **{hq['of_them_in_dallas_county']}**; reporting in the "
      f"30 days before the sensor list was fetched ({q['sensor_list_fetched_at_utc'][:10]}): "
      f"**{_dallas_active(zi)}**.")
    fetched = date.fromisoformat(q["sensor_list_fetched_at_utc"][:10])
    w(f"  > Sentence: \"Every hour, Shared Skies Alerts reads the public outdoor PurpleAir sensors in Dallas County "
      f"({_dallas_active(zi)} were reporting in {fetched.strftime('%B %Y')}; {q['outdoor_sensors_in_dallas_county']} "
      f"have been registered there).\"")
    w(f"- Alert threshold: **{pct(thr)}** chance of orange air (NowCast 35.5 µg/m³ or more) in the next 3 hours "
      f"(calibrated probability {thr:.3f}, chosen to maximise F2 on the validation months).")
    w(f"- Sensor-first radius: **{C.SENSOR_FIRST_KM:g} km**. Cooldown: **{C.COOLDOWN_H} hours** per ZIP and level.")
    w(f"  > Sentence: \"It sends an alert when the forecast chance of orange air in the next three hours reaches "
      f"{pct(thr)}, or at once when any sensor in or within {C.SENSOR_FIRST_KM:g} km of a ZIP code already reads "
      f"orange, and it sends at most one alert per ZIP code and level every {C.COOLDOWN_H} hours.\"")
    zc = zi["counts"]
    w(f"- Dallas County ZIP codes covered: **{zc['zips']}**; with a sensor inside or within {C.ZIP_BUFFER_KM:g} km: "
      f"**{zc['zips_with_sensor_inside_or_within_buffer']}**; the other **{zc['zips_using_nearest']}** use the nearest "
      f"sensor and carry the distance note (nearest sensor more than {C.DISTANCE_NOTE_KM:g} km away).")
    w("")
    w("## How we tested it")
    w("")
    w(f"- Dates (local): training {sp['train'][0]} to {sp['train'][1]}; validation {sp['validation'][0]} to "
      f"{sp['validation'][1]}; test {sp['test'][0]} to {sp['test'][1]}. Each part has events: "
      + "; ".join(f"{k} {ds['splits'][k]['level1_events_all_sensors']:,}" for k in ("train", "validation", "test"))
      + " level-1 events (all sensors).")
    w(f"- Training area: **{q['outdoor_sensors_in_training_counties']}** outdoor PurpleAir sensors registered in "
      f"the eight North Texas counties (**{q['outdoor_sensors_in_dallas_county']}** in Dallas County), assigned to "
      f"counties by point in polygon against the 2020 Census TIGER boundaries; **{hq['sensors_with_data_in_range']}** "
      f"had data in the date range (**{hq['of_them_in_dallas_county']}** in Dallas County).")
    w(f"- Held-out sensors: **{pct(ds['held_out_share'])}** of sensors (**{ds['held_out_count']}** of "
      f"{ds['sensors_with_valid_hours']}), chosen by sensor with seed {C.SEED}; never training targets, still used "
      f"as neighbors. Test sensors: {ev['test_sensors']} ({ev['test_sensors_held_out']} held out).")
    w(f"- Data: **{ds['sensors_with_valid_hours']}** sensors, **{ds['sensor_hours_valid']:,}** valid sensor-hours after "
      f"cleaning, **{ds['nowcast_hours_ge_35_5']:,}** sensor-hours with a NowCast at or above 35.5 µg/m³ "
      f"({ds['hourly_pm_hours_ge_35_5']:,} hourly values at or above 35.5).")
    trap = ev["accuracy_trap"]
    w(f"- Never-alerts accuracy: **{pct(trap['never_alert_accuracy'], 1)}** of {trap['labeled_test_hours']:,} test "
      f"hours had no orange air in the next 3 hours.")
    w(f"  > Sentence: \"Because unhealthy air is rare, a model that never alerts would be right "
      f"{pct(trap['never_alert_accuracy'], 1)} of the time, so we report hit rate and false alarms instead of accuracy.\"")
    w("- Methods on all test sensors (hit = an alert in the 3 hours before onset or at onset; false alarm = an alert "
      "issued outside an event with no onset in the next 3 hours; lead time = onset minus the first alert in that "
      "window):")
    w("  " + method_line("Forecast + sensor-first rule (ours)", ours))
    w("  " + method_line("Forecast alone", fc))
    w("  " + method_line("Current reading only", cur))
    w("  - **Nearest official monitor:** not run (optional; see DIFFERENCES_FROM_SPEC.md).")
    w("- Held-out sensors only:")
    for k, name in (("ours", "Forecast + sensor-first rule (ours)"), ("forecast", "Forecast alone"),
                    ("current", "Current reading only")):
        w("  " + method_line(name, h[k]))
    if ours.get("misses_warned_earlier"):
        w(f"- Note on the definitions: {ours['misses_warned_earlier']} of our {ours['events'] - ours['hits']} misses "
          f"had an alert 4 or 5 hours before onset; the {C.COOLDOWN_H}-hour cooldown then blocked a second alert "
          f"inside the 3-hour window, so the definition counts them as misses (and the early alert as a false alarm).")
    cal = ev["calibration"]
    band = cal["band_0_6_to_0_8"]
    w(f"- Calibration (test hours): Brier score **{cal['brier']:.4f}**; when the calibrated chance was 0.6 to 0.8, "
      f"orange air followed **{pct(band['observed_rate'])}** of the time ({band['rows']:,} hours). "
      f"Reliability curve: `alerts/eval/reliability.png`.")
    if ev.get("shap"):
        top = ", ".join(f"{t['feature']} ({t['mean_abs_shap']:.3f})" for t in ev["shap"]["top5"])
        w(f"- SHAP top 5 inputs (mean |SHAP|, {ev['shap']['rows']:,} test hours): {top}. Chart: "
          f"`alerts/eval/shap_top5.png`.")
    if mt:
        reasons = ", ".join(f"{k} {v}" for k, v in sorted(mt["reasons"].items(), key=lambda kv: -kv[1])) or "none"
        w(f"- Message test: **{mt['passed']} of {mt['n']}** AI-written messages passed every check "
          f"({pct(mt['pass_rate'])}); failure reasons: {reasons}. Model: {mt['model']}. Every failure was replaced by "
          f"the fixed template.")
    else:
        w("- Message test: **pending** (needs ANTHROPIC_API_KEY; run `python -m alerts.message_test`, then rerun "
          "`python -m alerts.report`).")
    fa = ev.get("fairness")
    if fa:
        lo, hi = fa["lower_income_half"], fa["upper_income_half"]
        w(f"- Fairness (our method; sensors split at the median tract income of ${fa['median_income']:,.0f}, "
          f"{fa['sensors_with_income']} test sensors with an income): lower-income half hit rate "
          f"**{pct(lo['hit_rate'])}**{ci((lo.get('ci95') or {}).get('hit_rate'))}, {lo['events']} events at "
          f"{lo['sensors']} sensors;{few(lo['events'])} upper-income half **{pct(hi['hit_rate'])}**"
          f"{ci((hi.get('ci95') or {}).get('hit_rate'))}, {hi['events']} events at {hi['sensors']} sensors."
          f"{few(hi['events'])} Source: {fa['source']}.")
    w("")
    w("## Learning Achievements")
    w("")
    w(f"- **{years:.1f} years** of North Texas data combined ({C.HISTORY_START} to {C.HISTORY_END}): "
      f"{ds['sensors_with_valid_hours']} sensors in eight counties, {ds['sensor_hours_valid']:,} sensor-hours, with "
      f"hourly weather for {len(set(_cells()))} weather grid cells.")
    w("")
    if reg:
        w("## Optional: exact-value regression")
        w("")
        w(method_line("LightGBM regressor of the max NowCast over the next 3 hours (alert at 35.5)", reg))
        w("")
    w("## Level 2 (red, NowCast 55.5 or more)")
    w("")
    l2 = tr["level2"]
    w(f"- Level-2 events in the training data: {l2['training_events']} (threshold for a second model: "
      f"{l2['min_events']}). Decision: {l2['decision']}.")
    s2 = ev.get("level2_sensor_first")
    if s2:
        w("  " + method_line("Level 2 by the sensor-first rule", s2))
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
    w(f"- Replays for the video: " + ", ".join(f"`{r['event_id']}` ({r['place']}, {r['onset_local']}, first alert "
                                                f"{r['lead_h']} h before onset by {r['first_alert_reason']})"
                                                for r in ev.get("replays", [])) + ".")
    return "\n".join(L) + "\n"


def _months(rng):
    a, b = date.fromisoformat(rng[0]), date.fromisoformat(rng[1])
    if a.year == b.year:
        return f"{a.strftime('%B')} to {b.strftime('%B')} {b.year}"
    return f"{a.strftime('%B %Y')} to {b.strftime('%B %Y')}"


def _dallas_active(zi) -> int:
    sens = json.loads((C.STATIC / "sensors.json").read_text())
    from datetime import datetime
    fetched = int(datetime.fromisoformat(sens["fetched_at_utc"]).timestamp())
    cut = fetched - zi["rules"]["active_days"] * 86400
    return sum(1 for s in sens["sensors"] if s["county_fips"] == C.OPERATING_COUNTY and (s.get("last_seen") or 0) >= cut)


def _cells():
    from . import weather as W
    try:
        return W.training_cells()
    except FileNotFoundError:
        return []


def main():
    text = build()
    (C.EVAL / "REPORT_NUMBERS.md").write_text(text)
    print(text)


if __name__ == "__main__":
    main()
