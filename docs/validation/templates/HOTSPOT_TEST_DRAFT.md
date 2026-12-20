<!-- output: docs/collab/HOTSPOT_TEST_DRAFT.md -->
<!-- literals: 0.5 0.95 1 2 3 12 20 70 75 80 90 200 2025 -->
# DRAFT for discussion with Dr. Yunyao Li: a prospective hotspot test in Dallas-Fort Worth

**Status: draft.** Nothing here has been run, bought or deployed. Every number
below is read from `docs/validation/results/hotspot_power.json`, written by
`python -m pipeline.validation.hotspot_power` from data already in this
repository. The design choices are proposals to be changed.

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
   midpoint, so each unit's constant offset cancels in the pair's difference.
   This matters: even well-matched units sit {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/offset_between_units_sd|.1f}} ug/m3 apart on average
   (standard deviation of the offsets), more than most of the differences to be measured.
5. **Score.** For each pair, the map whose predicted difference is nearer the
   measured difference wins the pair. A two-sided sign test over pairs says
   whether one map wins more often than chance; the paired errors give the size.

## What the noise allows

Close pairs of network sensors show how much two units disagree about the same
air once their constant offset is removed:

| Pairs | Number | Median distance | Daily SD of the difference | SD of a 12-week mean |
|---|---|---|---|---|
| Every network pair within 0.5 km | {{hotspot_power.json:A_noise_between_close_sensors/network_as_it_is/pairs}} | {{hotspot_power.json:A_noise_between_close_sensors/network_as_it_is/median_km|.2f}} km | {{hotspot_power.json:A_noise_between_close_sensors/network_as_it_is/sd_daily_difference_median|.1f}} ug/m3 | {{hotspot_power.json:A_noise_between_close_sensors/network_as_it_is/w_week_mean/12/sd_of_block_mean|.2f}} ug/m3 |
| Well-matched pairs (within 1 km, daily r of 0.95 or more) | {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/pairs}} | {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/median_km|.2f}} km | {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/sd_daily_difference_median|.1f}} ug/m3 | {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/w_week_mean/12/sd_of_block_mean|.2f}} ug/m3 |

The noise falls slowly with averaging (day-to-day differences persist: the
median lag-one autocorrelation is {{hotspot_power.json:A_noise_between_close_sensors/well_matched_units/lag1_autocorrelation_median|.2f}}), so a longer test helps less than
one would hope and more units per site help more.

**One pair.** With well-matched units, the swap halfway and a {{hotspot_power.json:C_power/alpha|pct0}} chance of
naming the wrong map, a 12-week test settles a disagreement between two frozen
calls only if they differ by at least:

| Units per site | Swap halfway | Side by side first, no swap |
|---|---|---|
| 1 | {{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/1/crossover/smallest_disagreement|.1f}} ug/m3 | {{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/1/colocate_first/smallest_disagreement|.1f}} ug/m3 |
| 2 | {{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/2/crossover/smallest_disagreement|.1f}} ug/m3 | {{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/2/colocate_first/smallest_disagreement|.1f}} ug/m3 |
| 3 | {{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/3/crossover/smallest_disagreement|.1f}} ug/m3 | {{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/3/colocate_first/smallest_disagreement|.1f}} ug/m3 |

With unscreened network units the figure for 3 units per site is
{{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/network_as_it_is/12/3/crossover/smallest_disagreement|.1f}} ug/m3: screening the units is not optional.

**Many pairs.** If the better map is nearer the measurement in 70%, 80% or 90% of
pairs, a sign test needs {{hotspot_power.json:C_power/pairs_for_a_sign_test/0.7/pairs}}, {{hotspot_power.json:C_power/pairs_for_a_sign_test/0.8/pairs}} or {{hotspot_power.json:C_power/pairs_for_a_sign_test/0.9/pairs}} pairs for {{hotspot_power.json:C_power/power|pct0}} power. That win rate depends on how
far apart the frozen calls are, compared with the noise.

## What this says about the maps we have now

Holding DFW out of training ({{hotspot_power.json:B_dfw_pairs/dfw_sensors}} sensors, {{hotspot_power.json:B_dfw_pairs/pairs}} pairs 2 to 20 km apart), the measured
difference between two sites has a median size of {{hotspot_power.json:B_dfw_pairs/abs_observed_difference/p50|.1f}} ug/m3. The model and
kriging disagree with each other about those differences by a median of
{{hotspot_power.json:B_dfw_pairs/abs_disagreement_model_vs_kriging/p50|.2f}} ug/m3 and at most {{hotspot_power.json:B_dfw_pairs/largest_disagreement_model_vs_kriging|.2f}} ug/m3. Not one pair reaches the {{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/3/crossover/smallest_disagreement|.1f}} ug/m3 that
one pair can settle. Telling those two apart by measurement would take
{{hotspot_power.json:C_power/sign_test_when_single_pairs_stay_noisy/well_matched_units/by_size_of_disagreement/p90/pairs}} pairs even if every pair were chosen at the top tenth of their disagreement
(12 weeks, 3 units per site), and {{hotspot_power.json:C_power/sign_test_when_single_pairs_stay_noisy/well_matched_units/by_size_of_disagreement/p50/pairs}} at a typical one, and both counts assume that one of the
two maps is exactly right.

Both sensor-based maps smooth across a city; neither can see a source the
sensors cannot see. **The test is worth running against a map that can**: CMAQ
at 200 m resolves roads and plants. The deciding input is CMAQ's own call: how
many DFW site pairs does CMAQ put {{hotspot_power.json:C_power/smallest_disagreement_one_pair_can_settle/well_matched_units/12/3/crossover/smallest_disagreement|.1f}} ug/m3 or more apart where the sensor maps do not?

A caution on the sensor pairs used here: in a held-out city with live
neighbours, each sensor of a pair is a neighbour of the other, so a reading
that is high at one site pulls the prediction up at the other. The predicted
differences then run against the measured ones (correlation {{hotspot_power.json:B_dfw_pairs/correlation_of_model_difference_with_observed|.2f}} for the model). They
size the disagreement between maps but cannot score it. EPA monitors never feed
the maps, so pairs of monitors can: over the four largest cities ({{hotspot_power.json:D_epa_monitor_pairs/all_four_cities/pairs}} pairs of
{{hotspot_power.json:D_epa_monitor_pairs/all_four_cities/monitors_in_pairs}} monitors, 2025 on), the model calls the dirtier monitor of a pair right in
{{hotspot_power.json:D_epa_monitor_pairs/all_four_cities/share_of_pairs_with_the_sign_right_model|pct0}} of pairs ({{hotspot_power.json:D_epa_monitor_pairs/all_four_cities/share_of_pairs_with_the_sign_right_model_ci95|cipct0}}, resampling whole monitors) and kriging in
{{hotspot_power.json:D_epa_monitor_pairs/all_four_cities/share_of_pairs_with_the_sign_right_kriging|pct0}} ({{hotspot_power.json:D_epa_monitor_pairs/all_four_cities/share_of_pairs_with_the_sign_right_kriging_ci95|cipct0}}). In DFW alone there are {{hotspot_power.json:D_epa_monitor_pairs/DFW/pairs}} monitor pairs, too few to say more.

## Limits of these numbers

- Close network pairs are not truly side by side. Part of their difference
  is real air, so the noise above is an upper bound for units on one pole.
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
