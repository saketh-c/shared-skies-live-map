<!-- output: docs/collab/HOTSPOT_TEST_DRAFT.md -->
<!-- literals: 0.5 0.95 1 2 3 5 12 20 70 75 80 90 200 2025 -->
<!-- template: the literals are design choices (distances, the 12-week window, units per site, win rates,
the 75 ug/m3 cap on readings, the 5 km buffer, the 0.95 screen), CMAQ's 200 m grid and a year. -->
# DRAFT for discussion with Dr. Yunyao Li: a prospective hotspot test in Dallas-Fort Worth

**Status: draft.** Nothing here has been run, bought or deployed. Every number
below is read from `docs/validation/results/hotspot_power.json`, written by
`python -m pipeline.validation.hotspot_power` from data already in this
repository. The design choices are proposals to be changed.

A first version of this draft overstated the instrument noise: it measured
noise around each sensor pair's offset over several years, which keeps slow
drift that the designs below cancel. It said a pair needs a disagreement of
{{superseded/hotspot_power_whole_record_offset.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/3/crossover/smallest_disagreement|.2f}} ug/m3 to be settled; running each design on the sensor record gives
{{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/3/crossover/smallest_disagreement|.2f}} ug/m3. The first version is kept in
`docs/validation/results/superseded/`.

## The question

When two maps of PM2.5 disagree about which of two nearby places has the
dirtier air, which map is right? Retrospective scores cannot answer this
where there is no sensor, which is where a map matters. A prospective test can:
freeze each map's call before measuring, then measure.

Candidate maps: CMAQ at 1 km and 200 m, a satellite-derived PM2.5 product,
this project's model, and kriging of the PurpleAir network.

## Proposed design

1. **Pick pairs.** Pairs of sites 2 to 20 km apart in DFW where the maps under
   test disagree about the sign of the difference between the two sites, or
   about its size by at least the amount one pair can settle (below). Sites
   need power, a safe mounting and a host.
2. **Freeze the calls.** Each map's prediction for every site and day is
   archived with a hash before the measurement it will be compared with
   (the live map already writes such a log; CMAQ would be run without access
   to the new sensors).
3. **Match the instruments first.** All units stand together for
   {{hotspot_power.json:C_power/colocation_weeks}} weeks, ideally beside an EPA monitor. A unit whose daily readings
   correlate below the group's (the network's well-matched pairs below reach
   a median r of {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/correlation_of_daily_readings_median|.2f}}) is not deployed.
4. **Swap halfway.** Units at the two sites of a pair trade places at the
   midpoint, so each unit's constant offset, and most of a slow drift, cancels
   in the pair's difference. Offsets are not small: between well-matched
   units the median offset is {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/offset_between_units_median_abs|.1f}} ug/m3 and a tenth of pairs are
   offset by {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/offset_between_units_p90_abs|.1f}} ug/m3 or more. The median difference measured
   between two DFW sites is {{hotspot_power.json:B_dfw_pairs/abs_observed_difference/p50|.1f}} ug/m3.
5. **Score.** For each pair, the map whose predicted difference is nearer the
   measured difference wins the pair. A two-sided sign test over pairs says
   whether one map wins more often than chance; the paired errors give the size.

## What the noise allows

Close pairs of network sensors play the two sites of a pair: each design is
run on their record, window after window, as it would be run in the field.
They read nearly the same air, so whatever a design reports is its error.

| Pairs | Number | Median distance | Daily SD of the difference | Error of a 12-week test, swap halfway | Error, side by side first |
|---|---|---|---|---|---|
| Every network pair within 0.5 km | {{hotspot_power.json:A_noise_between_close_sensors/network_as_it_is/pairs}} | {{hotspot_power.json:A_noise_between_close_sensors/network_as_it_is/median_km|.2f}} km | {{hotspot_power.json:A_noise_between_close_sensors/network_as_it_is/sd_daily_difference_median|.1f}} ug/m3 | {{hotspot_power.json:A_noise_between_close_sensors/network_as_it_is/design_error/crossover/12/rms_error|.2f}} ug/m3 | {{hotspot_power.json:A_noise_between_close_sensors/network_as_it_is/design_error/colocate_first/12/rms_error|.2f}} ug/m3 |
| Well-matched pairs (within 1 km, daily r of 0.95 or more) | {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/pairs}} | {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/median_km|.2f}} km | {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/sd_daily_difference_median|.1f}} ug/m3 | {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/design_error/crossover/12/rms_error|.2f}} ug/m3 | {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/design_error/colocate_first/12/rms_error|.2f}} ug/m3 |

The errors are root mean squares over every 12-week window of every pair
({{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/design_error/crossover/12/windows}} windows for the well-matched pairs). Swapping halfway is the better
design by far. Side by side first learns the offset in {{hotspot_power.json:C_power/colocation_weeks}} weeks, and day-to-day
differences persist (median lag-one autocorrelation {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/lag1_autocorrelation_median|.2f}}), so that
offset carries an error a longer test cannot average away: for well-matched
units its error is {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/design_error/colocate_first/1/rms_error|.2f}} ug/m3 over 1 week and {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/design_error/colocate_first/12/rms_error|.2f}} over 12, while the swap
falls from {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/design_error/crossover/1/rms_error|.2f}} to {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/design_error/crossover/12/rms_error|.2f}}.

**One pair.** With well-matched units and a {{hotspot_power.json:C_power/alpha|pct0}} chance of naming the wrong map,
a 12-week test settles a disagreement between two frozen calls only if they
differ by at least:

| Units per site | Swap halfway | Side by side first, no swap |
|---|---|---|
| 1 | {{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/1/crossover/smallest_disagreement|.2f}} ug/m3 | {{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/1/colocate_first/smallest_disagreement|.2f}} ug/m3 |
| 2 | {{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/2/crossover/smallest_disagreement|.2f}} ug/m3 | {{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/2/colocate_first/smallest_disagreement|.2f}} ug/m3 |
| 3 | {{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/3/crossover/smallest_disagreement|.2f}} ug/m3 | {{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/3/colocate_first/smallest_disagreement|.2f}} ug/m3 |

With unscreened network units the figure for 3 units per site and a swap is
{{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/network_as_it_is/12/3/crossover/smallest_disagreement|.2f}} ug/m3: screening the units matters. Dividing by the square root of
the number of units assumes their errors are independent; units of one batch
may share errors, in which case extra units help less than this.

**Many pairs.** If the better map is nearer the measurement in 70%, 80% or 90% of
pairs, a sign test needs {{hotspot_power.json:C_power/pairs_for_a_sign_test/0.7/pairs}}, {{hotspot_power.json:C_power/pairs_for_a_sign_test/0.8/pairs}} or {{hotspot_power.json:C_power/pairs_for_a_sign_test/0.9/pairs}} pairs for {{hotspot_power.json:C_power/power|pct0}} power. These are the
smallest numbers from which every larger number keeps that power: an exact
test's power saws up and down, and {{hotspot_power.json:C_power/pairs_for_a_sign_test/0.7/first_n_with_the_power}}, {{hotspot_power.json:C_power/pairs_for_a_sign_test/0.8/first_n_with_the_power}} and {{hotspot_power.json:C_power/pairs_for_a_sign_test/0.9/first_n_with_the_power}} pairs first reach it but can
lose it when a pair is added. The win rate depends on how far apart the frozen
calls are, compared with the noise.

## What this says about the maps we have now

Holding DFW out of training ({{hotspot_power.json:B_dfw_pairs/dfw_sensors}} sensors, {{hotspot_power.json:B_dfw_pairs/pairs}} pairs 2 to 20 km apart), the measured
difference between two sites has a median size of {{hotspot_power.json:B_dfw_pairs/abs_observed_difference/p50|.1f}} ug/m3. Over 12-week
windows, the length of the test ({{hotspot_power.json:B_dfw_pairs/disagreement_model_vs_kriging_by_window/12/windows|,d}} windows of {{hotspot_power.json:B_dfw_pairs/disagreement_model_vs_kriging_by_window/12/pairs}} pairs), the model and
kriging disagree about those differences by a median of {{hotspot_power.json:B_dfw_pairs/disagreement_model_vs_kriging_by_window/12/p50|.2f}} ug/m3; a tenth of
windows disagree by {{hotspot_power.json:B_dfw_pairs/disagreement_model_vs_kriging_by_window/12/p90|.2f}} or more, and the largest by {{hotspot_power.json:B_dfw_pairs/disagreement_model_vs_kriging_by_window/12/max|.2f}}.
{{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/3/crossover/dfw/windows_at_or_above}} windows ({{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/3/crossover/dfw/share_of_windows|pct1}}), in {{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/3/crossover/dfw/pairs_with_a_window_at_or_above}} of the pairs, reach the {{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/3/crossover/smallest_disagreement|.2f}} ug/m3 that one pair
can settle with 3 well-matched units per site and a swap. So some pairs
where these two maps disagree could each be settled, if they were found in
advance. As a sign test, telling the two maps apart would take
{{hotspot_power.json:C_power/sign_test_when_single_pairs_stay_noisy/well_matched_units/by_size_of_disagreement/p90/pairs}} pairs chosen at the top tenth of their disagreement (12 weeks, 3 units per
site, a swap) and {{hotspot_power.json:C_power/sign_test_when_single_pairs_stay_noisy/well_matched_units/by_size_of_disagreement/p50/pairs}} at a typical one, and both counts assume that one of the
two maps is exactly right.

These disagreements come from a model that never saw DFW, at sites that
already have a sensor. The live model is trained with DFW and the real sites
would have no sensor; whether that makes the maps disagree more was not
measured with sensor pairs. At the {{hotspot_power.json:D_epa_monitor_pairs/buffer_5_km/DFW/pairs_2_to_20_km/pairs}} pairs of DFW EPA monitors 2 to 20 km
apart, with a model trained on DFW and no sensor within 5 km of either
monitor, the 12-week disagreement has a median of {{hotspot_power.json:D_epa_monitor_pairs/buffer_5_km/DFW/disagreement_model_vs_kriging_12_week_windows_2_to_20_km/p50|.2f}} ug/m3 and a
largest value of {{hotspot_power.json:D_epa_monitor_pairs/buffer_5_km/DFW/disagreement_model_vs_kriging_12_week_windows_2_to_20_km/max|.2f}}: too few pairs to say more.

Both sensor-based maps smooth across a city; neither can see a source the
sensors cannot see. **The test is worth running against a map that can**: CMAQ
at 200 m resolves roads and plants. The deciding input is CMAQ's own call: how
many DFW site pairs does CMAQ put {{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/3/crossover/smallest_disagreement|.2f}} ug/m3 or more apart where the sensor
maps do not?

A caution on the sensor pairs used here: in a held-out city with live
neighbours, each sensor of a pair is a neighbour of the other, so a reading
that is high at one site pulls the prediction up at the other. The predicted
differences then run against the measured ones (correlation {{hotspot_power.json:B_dfw_pairs/correlation_of_model_difference_with_observed|.2f}} for the model). They
size the disagreement between maps but cannot score it.

EPA monitors never feed the maps, so pairs of monitors can score them, with
one caution: the PurpleAirs beside a monitor do feed the maps there
({{hotspot_power.json:D_epa_monitor_pairs/buffer_0_km/texas_monitors_with_a_sensor_within_5_km}} of the {{hotspot_power.json:D_epa_monitor_pairs/buffer_0_km/texas_monitors}} Texas monitors have one within 5 km). Over the four largest
cities from 2025 on, intervals resampling whole monitors:

| Monitor pairs | Pairs | Model calls the dirtier monitor right | Kriging |
|---|---|---|---|
| Any distance (median {{hotspot_power.json:D_epa_monitor_pairs/buffer_0_km/all_four_cities/any_distance/median_km|.0f}} km), every sensor | {{hotspot_power.json:D_epa_monitor_pairs/buffer_0_km/all_four_cities/any_distance/pairs}} | {{hotspot_power.json:D_epa_monitor_pairs/buffer_0_km/all_four_cities/any_distance/share_of_pairs_with_the_sign_right_model|pct0}} ({{hotspot_power.json:D_epa_monitor_pairs/buffer_0_km/all_four_cities/any_distance/share_of_pairs_with_the_sign_right_model_ci95|cipct0}}) | {{hotspot_power.json:D_epa_monitor_pairs/buffer_0_km/all_four_cities/any_distance/share_of_pairs_with_the_sign_right_kriging|pct0}} ({{hotspot_power.json:D_epa_monitor_pairs/buffer_0_km/all_four_cities/any_distance/share_of_pairs_with_the_sign_right_kriging_ci95|cipct0}}) |
| 2 to 20 km, every sensor | {{hotspot_power.json:D_epa_monitor_pairs/buffer_0_km/all_four_cities/pairs_2_to_20_km/pairs}} | {{hotspot_power.json:D_epa_monitor_pairs/buffer_0_km/all_four_cities/pairs_2_to_20_km/share_of_pairs_with_the_sign_right_model|pct0}} ({{hotspot_power.json:D_epa_monitor_pairs/buffer_0_km/all_four_cities/pairs_2_to_20_km/share_of_pairs_with_the_sign_right_model_ci95|cipct0}}) | {{hotspot_power.json:D_epa_monitor_pairs/buffer_0_km/all_four_cities/pairs_2_to_20_km/share_of_pairs_with_the_sign_right_kriging|pct0}} ({{hotspot_power.json:D_epa_monitor_pairs/buffer_0_km/all_four_cities/pairs_2_to_20_km/share_of_pairs_with_the_sign_right_kriging_ci95|cipct0}}) |
| 2 to 20 km, no sensor within 5 km | {{hotspot_power.json:D_epa_monitor_pairs/buffer_5_km/all_four_cities/pairs_2_to_20_km/pairs}} | {{hotspot_power.json:D_epa_monitor_pairs/buffer_5_km/all_four_cities/pairs_2_to_20_km/share_of_pairs_with_the_sign_right_model|pct0}} ({{hotspot_power.json:D_epa_monitor_pairs/buffer_5_km/all_four_cities/pairs_2_to_20_km/share_of_pairs_with_the_sign_right_model_ci95|cipct0}}) | {{hotspot_power.json:D_epa_monitor_pairs/buffer_5_km/all_four_cities/pairs_2_to_20_km/share_of_pairs_with_the_sign_right_kriging|pct0}} ({{hotspot_power.json:D_epa_monitor_pairs/buffer_5_km/all_four_cities/pairs_2_to_20_km/share_of_pairs_with_the_sign_right_kriging_ci95|cipct0}}) |

Pairs at any distance mostly measure regional contrasts, not the nearby-site
contrasts this test is about. At 2 to 20 km every interval is wide and they
overlap: these pairs cannot rank the maps. In DFW alone there are
{{hotspot_power.json:D_epa_monitor_pairs/buffer_0_km/DFW/pairs_2_to_20_km/pairs}} monitor pairs 2 to 20 km apart.

## Limits of these numbers

- Close network pairs are not truly side by side. Part of their difference
  is real air that changes over time, so the noise above is an upper bound
  for units on one pole.
- Selecting "well-matched" pairs by their correlation picks the pairs that
  happened to agree, which makes that noise a lower bound. The truth for a
  screened deployment lies between the two rows of the first table.
- The noise comes from days at or below 75 ug/m3, mostly outside smoke
  events. A smoke episode inside the window would dominate a 12-week mean.
- PurpleAir units need the EPA correction to read on the monitors' scale. The
  correction moves both sites of a pair alike, so it matters little for a
  difference, but it does matter for absolute values.

## Questions for Dr. Li

1. Can CMAQ (1 km, 200 m) be run for a DFW window chosen in advance, with its
   daily site values archived before the sensors go up?
2. Which site pairs would CMAQ choose as the strongest test of fine-scale
   sources (roads, rail yards, plants), and how far apart does it put them?
3. Is a 12-week window in one season the right unit, or should the test cover
   two seasons with fewer pairs?
