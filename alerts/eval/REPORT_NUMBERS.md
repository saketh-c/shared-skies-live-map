# Shared Skies Alerts: numbers for the report

Written by `python -m alerts.report` from the JSON files the pipeline wrote; nothing here is typed by hand. Each value the spec asks for comes with a sentence it can go into (the Notes at the end are background). Rates are shares of events (hit rate) or of alerts (false alarms); 95% confidence intervals come from a bootstrap that resamples whole days (2000 resamples), because one smoke plume or one night of fireworks reaches many sensors at once.

## Summary

- **X, hit rate (ours, all test sensors): 92%** (95% CI 87% to 98%), 81 of 88 events.
- **Y, median lead time: 0 hours** (95% CI 0 to 0 h); 29 of the 81 warned events got their alert at least 1 hour before onset, the rest in the onset hour.
- **Z, forecast alerts followed by unhealthy air: 26%** (100 minus the forecast-alone false-alarm share of 74%, over 111 forecast alerts issued outside events).

> Sentence: "In tests on data from July to November 2026, months the model never saw, Shared Skies Alerts warned of 92% of unhealthy-air events, most often in the hour the air turned orange (29 of 81 warnings came at least an hour ahead), and 26% of the forecast alerts it issued while the air was not already unhealthy were followed by unhealthy air within 3 hours."

## How it works

- Outdoor PurpleAir sensors registered in Dallas County: **50**; that returned history data for 2024-01-01 to 2026-11-30: **33** (**31** with at least one valid hour after cleaning); reporting in the 30 days before the sensor list was fetched (2026-12-21): **11**, of which **2** were left out because every hour they reported in the last 30 days of the history failed the cleaning rules, and **3** because their hours mostly failed them when the air was not clean, leaving **6**.
  > Sentence: "Every hour, Shared Skies Alerts reads 39 public outdoor PurpleAir sensors in and around Dallas County: 9 of them in the county (6 Dallas County sensors were reporting usable data when we checked in December 2026; 50 have been registered there)."
- Alert threshold: **14%** chance of orange air (NowCast 35.5 µg/m³ or more) in the next 3 hours (calibrated probability 0.143, chosen to maximise F2 on the validation months).
- Sensor-first radius: **1.5 km**. Cooldown: **6 hours** per ZIP and level, with the exceptions in `DIFFERENCES_FROM_SPEC.md`, item 18 (the tests above use none of them).
  > Sentence: "It sends an alert when the forecast chance of orange air in the next three hours reaches 14%, or at once when any sensor in or within 1.5 km of a ZIP code already reads orange. After an alert it waits 6 hours before the ZIP code's next one, unless the air gets worse than that alert said or turns bad again after the note that the alert is over."
- Dallas County ZIP codes covered: **95**; with a working sensor inside or within 1.5 km: **22**; the other **73** use the nearest working sensor, and **73** of those carry the distance note (that sensor more than 2 km away).
  > Sentence: "Of Dallas County's 95 ZIP codes, 22 have a working sensor inside them or within 1.5 km; the other 73 use the nearest working sensor, which is more than 2 km away for all 73 of them, so their emails say how far it is."
- Sensors behind the ZIP codes, by county: the 95 ZIP codes use **25** sensors, **6** in Dallas County and 19 in 5 neighboring counties (7 in Ellis, 6 in Tarrant, 3 in Collin, 2 in Denton and 1 in Kaufman); with their neighbors within 10 km, which the forecast uses as inputs, the hourly job reads **39** (**9** in Dallas County). **26** of the ZIP codes use only sensors outside Dallas County.
  > Sentence: "Many of the nearest sensors are in neighboring counties: for 26 of Dallas County's 95 ZIP codes, every sensor the alerts use is outside the county."
- Sensors with a broken channel (`eval/sensor_rule_check.json`): the ZIP codes also use none of **12** sensors in the eight counties whose hours mostly failed the cleaning rules when the air was not clean (a channel at 10 µg/m³ or more) in the last 14 days of the history. Tried on 34 dates from 2024-02-15 to 2026-11-01, judging by the days before each date only: in the next 30 days, **11.2%** of such hours passed at the sensors this rule adds to those left out and **95.8%** at the ones kept (86.7% without this rule).
  > Sentence: "We leave out sensors with a broken channel, which can look fine until the air gets worse: in 34 monthly checks on past data, the sensors this rule finds passed our quality checks in only 11% of the hours of the next 30 days in which one of their two channels read 10 µg/m³ or more, and the sensors we kept in 96%."

## How we tested it

- Dates (local): training 2024-01-01 to 2025-12-31; validation 2026-01-01 to 2026-06-30; test 2026-07-01 to 2026-11-30. Each part has events: train 454; validation 146; test 88 level-1 events (all sensors).
  > Sentence: "We trained the model on data from January 2024 to December 2025, tuned it and chose its alert threshold on January to June 2026, and tested it on July to November 2026, months it never saw while it was being built."
- Training area: **284** outdoor PurpleAir sensors registered in the eight North Texas counties (**50** in Dallas County), assigned to counties by point in polygon against the 2020 Census TIGER boundaries; **157** returned history data for 2024-01-01 to 2026-11-30 (**33** in Dallas County), and **153** had at least one valid hour after cleaning (**31** in Dallas County).
- Held-out sensors: **20%** of sensors (**31** of the 157 sensors with history rows), chosen by sensor with seed 42; never training targets, still used as neighbors. Test sensors (a valid NowCast in the test period): 79 (15 held out).
  > Sentence: "To check that it works at sensors it was never trained to forecast, we held out 20% of the sensors (31 of 157); at those sensors it warned of 85% of unhealthy-air events (11 of 13, too few events to be sure)."
- Data: **153** sensors, **1,394,314** valid sensor-hours after cleaning; a NowCast for **1,397,425** sensor-hours (it also covers a few hours without a valid reading of their own), **3,012** of them at or above 35.5 µg/m³ (3,739 hourly values at or above 35.5).
  > Sentence: "After cleaning, the data held 1,394,314 hourly readings from 153 sensors; the NowCast, computed for 1,397,425 sensor-hours, was at or above 35.5 µg/m³, where the air turns orange, in 3,012 of them (0.2%)."
- Cleaning, of 1,616,456 sensor-hours with a reading: **3,393** dropped for a missing channel, **183,550** because the channels disagreed (the A/B rule), and **35,199** more by the range rule (a channel above 1,000 µg/m³; added to the spec's rules, see DIFFERENCES_FROM_SPEC.md) at 8 sensors.
  - Why the range rule: with the spec's rules alone, the data would have had **35,623** sensor-hours with a NowCast at or above 55.5 µg/m³ instead of **409**, 35,268 of them at the sensors the rule touched (sensors stuck at thousands of µg/m³ with both channels agreeing), and 74 level-2 training events instead of 47.
- Never-alerts accuracy: **99.7%** of 206,029 test hours had no orange air in the next 3 hours.
  > Sentence: "Because unhealthy air is rare, a model that never alerts would be right 99.7% of the time, so we report hit rate and false alarms instead of accuracy."
- Methods on all test sensors (hit = an alert in the 3 hours before onset or at onset; false alarm = an alert issued outside an event with no onset in the next 3 hours; lead time = onset minus the first alert in that window):
  - **Forecast + sensor-first rule (ours):** hit rate 92% (95% CI 87% to 98%) (81 of 88 events, 29 of them at least 1 hour before onset); false alarms 76% (95% CI 65% to 89%) of 121 alerts outside events; median lead time 0 h (95% CI 0 to 0 h).
    > Sentence: "Our method (the forecast plus the sensor-first rule) warned of 92% of events (81 of 88, 29 of them at least an hour ahead), with a median lead time of 0 hours; 76% of its 121 alerts outside an event were false alarms."
  - **Forecast alone:** hit rate 92% (95% CI 87% to 98%) (81 of 88 events, 29 of them at least 1 hour before onset); false alarms 74% (95% CI 62% to 88%) of 111 alerts outside events; median lead time 0 h (95% CI 0 to 0 h).
    > Sentence: "The forecast alone warned of 92% of events (81 of 88, 29 of them at least an hour ahead), with a median lead time of 0 hours; 74% of its 111 alerts outside an event were false alarms."
  - **Current reading only:** hit rate 98% (95% CI 94% to 100%) (86 of 88 events, 0 of them at least 1 hour before onset); no false alarms (it never alerted outside an event); median lead time 0 h (95% CI 0 to 0 h).
    > Sentence: "Alerting on the current reading alone warned of 98% of events (86 of 88, none of them an hour or more ahead), with a median lead time of 0 hours; it sent no alert outside an event, so it had no false alarms."
  - **Nearest official monitor:** not run (optional; see DIFFERENCES_FROM_SPEC.md).
- Held-out sensors only:
  - **Forecast + sensor-first rule (ours):** hit rate 85% (95% CI 62% to 100%) (11 of 13 events, 5 of them at least 1 hour before onset); false alarms 72% (95% CI 50% to 100%) of 18 alerts outside events; median lead time 0 h (95% CI 0 to 1 h). **Rests on only 13 events (and its false-alarm share on only 18 alerts): treat it as rough.**
  - **Forecast alone:** hit rate 85% (95% CI 62% to 100%) (11 of 13 events, 5 of them at least 1 hour before onset); false alarms 72% (95% CI 50% to 100%) of 18 alerts outside events; median lead time 0 h (95% CI 0 to 1 h). **Rests on only 13 events (and its false-alarm share on only 18 alerts): treat it as rough.**
  - **Current reading only:** hit rate 100% (95% CI 100% to 100%: zero width, so the bootstrap could not measure its uncertainty) (13 of 13 events, 0 of them at least 1 hour before onset); no false alarms (it never alerted outside an event); median lead time 0 h (95% CI 0 to 0 h). **Rests on only 13 events: treat it as rough.**
- Note on the definitions: All 7 of our misses had an alert 4 or 5 hours before onset; the 6-hour cooldown then blocked a second alert inside the 3-hour window, so the definition counts them as misses. 5 of those early alerts were also counted as false alarms; the other 2 came during an earlier event at the same sensor.
- Calibration (test hours): Brier score **0.0017**; when the calibrated chance was 0.6 to 0.8, orange air followed **72%** of the time (116 hours). Reliability curve: `alerts/eval/reliability.png`.
  > Sentence: "When the model gave a 60 to 80% chance of orange air, orange air followed 72% of the time (116 test hours), in line with the chance it gave; its Brier score was 0.0017 (0 is perfect, and the score is small partly because orange air is rare)."
- SHAP top 5 inputs (mean |SHAP|, 20,000 test hours): hour_cos (0.752), pm_lag1 (0.341), max_12h (0.260), rh_sensor (0.241), w_temp (0.230). Chart: `alerts/eval/shap_top5.png`.
  > Sentence: "The inputs that mattered most to the forecast were the time of day, the reading an hour earlier, the highest reading in the last 12 hours, the sensor's humidity and the temperature."
- Message test: **198 of 200** messages that the model wrote passed every check (99%); failure reasons, as messages per reason (one message can fail more than one check): doubled 2. Model: claude-haiku-5-5. Every message that failed a check was replaced by the fixed template.
  > Sentence: "Of 200 alert messages Claude wrote for real test-period alerts, 198 (99%) passed every automatic check; a fixed template replaced the 2 that failed."
- Fairness (our method; sensors split at the median tract income of $109,720, 79 test sensors with an income): lower-income half hit rate **93%** (95% CI 86% to 98%), 54 events at 18 of its 39 sensors; upper-income half **91%** (95% CI 84% to 100%), 34 events at 18 of its 40 sensors. Source: 2020 Census tracts (TIGERweb) and ACS 2020-2024 5-year estimates, table B19013 (median household income, 2024 dollars).
  > Sentence: "At the test sensors in census tracts with a median household income below $109,720 (the middle value across the test sensors), our method warned of 93% of 54 events; at those at or above it, 91% of 34 events, a difference well within the uncertainty (each rate lies inside the other's 95% confidence interval)."

## Learning Achievements

- **2.9 years** of North Texas data combined (2024-01-01 to 2026-11-30): 153 sensors in eight counties, 1,394,314 sensor-hours, with hourly weather for 60 weather grid cells.
  > Sentence: "We combined 2.9 years of North Texas air data (January 2024 to November 2026): 1,394,314 hourly readings from 153 PurpleAir sensors in eight counties, with hourly weather for 60 weather grid cells."

## Optional: exact-value regression

- **LightGBM regressor of the max NowCast over the next 3 hours (alert at 35.5):** hit rate 90% (95% CI 83% to 96%) (79 of 88 events, 12 of them at least 1 hour before onset); false alarms 59% (95% CI 43% to 85%) of 29 alerts outside events; median lead time 0 h (95% CI 0 to 0 h). **The false-alarm share rests on only 29 alerts: treat it as rough.**
  > Sentence: "A second model that predicts the highest NowCast of the next 3 hours, alerting when it reaches 35.5 µg/m³, warned of 90% of events (79 of 88, 12 of them at least an hour ahead), with a median lead time of 0 hours; 59% of its 29 alerts outside an event were false alarms."

## Level 2 (red, NowCast 55.5 or more)

- Level-2 events in the training data: 47 (threshold for a second model: 50). Decision: sensor-first rule only (fewer than 50 level-2 events in the training data).
  - **Level 2 by the sensor-first rule:** hit rate 95% (95% CI 88% to 100%) (36 of 38 events, 0 of them at least 1 hour before onset); false alarms 100% (95% CI 100% to 100%: zero width, so the bootstrap could not measure its uncertainty) of 7 alerts outside events; median lead time 0 h (95% CI 0 to 0 h). **The false-alarm share rests on only 7 alerts: treat it as rough.**
  > Sentence: "The training data had 47 red-level events, fewer than the 50 needed to train a second model, so red and purple alerts come only from current readings in or near a ZIP code (the sensor-first rule); on the test months that rule warned of 95% of red-level events (36 of 38, none of them an hour or more ahead)."
- Note on the definitions: Both level-2 misses had a level-2 alert 4 or 5 hours before onset; the 6-hour cooldown then blocked a second alert inside the 3-hour window, so the definition counts them as misses. Neither early alert was counted as a false alarm: both came during an earlier event at the same sensor.

## Notes

- Model: LightGBM, 63 leaves, learning rate 0.03, min child samples 50, 288 rounds (best validation average precision 0.728); test average precision 0.523.
- Training rows: 752,628 (2,067 positive); validation rows 185,954 (769 positive).
- Hour-level results at the threshold on the test hours: precision 64%, recall 55%.
- Dallas County sensors only (the operating area), our method: hit rate 86% (95% CI 0% to 100%) (6 of 7 events, 2 of them at least 1 hour before onset); false alarms 85% (95% CI 56% to 100%) of 13 alerts outside events; median lead time 0 h (95% CI 0 to 1 h). **Rests on only 7 events (and its false-alarm share on only 13 alerts): treat it as rough.**
- Replays for the video: `s196323_20260710T0300` (ZIP 75081, onset in the hour starting 2026-07-10T03:00, first alert 1 h before onset by forecast), `s144032_20261114T2100` (ZIP 75218, onset in the hour starting 2026-11-14T21:00, first alert 1 h before onset by forecast).
  - These times are the start of each hour. The replay player in the Alerts tab shows each hour at its end, when its reading was complete, so it shows each onset an hour later.
  - Only **2** test-period events at Dallas County sensors met the replay rule (our method warned of the event, with its alert 1 to 3 hours before onset), so there are 2 replays, not 3.
