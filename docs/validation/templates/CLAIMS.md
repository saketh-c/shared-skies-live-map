<!-- output: docs/validation/CLAIMS.md -->
<!-- literals: 0 8 26 95 240 2024 2025 0.7134 2.18 2.50 3.6 39,105 0.864 776 55.2 63.7 4.6 94.9 4.5 2.6 46 3.15 24 25 0.54 1.6 4.21 2.61 50 6 9 2026 -->
<!-- template: the literals are the figures being checked, quoted as they were published, plus the
distance (50 km) and dates that name them. Every number that checks a claim is a placeholder. -->
# Claims register

Every accuracy or placement claim the project has made in public, checked
against what the repository can regenerate. Each checking number below is read
from a results file a script wrote; the claimed figures are quoted as published.

Status words: **holds**; **holds, with a correction** (true as stated, but
misleading without one); **does not hold**; **no source** (the repository
cannot regenerate it). Material that is already submitted or published is
**flagged, not edited**.

## Live-map README (public repository; corrected on branch `validation-rebuild`, not on `main`)

| Claim | Status | Evidence | Done |
|---|---|---|---|
| "Honest leave-one-sensor-out (LOSO) CV R² = 0.7134" as the accuracy of the map | Holds as a number, wrong as a headline | Under LOSO every other sensor stays, a few km away. Kriging of the same sensors scores R² {{audit_reproduction.json:protocols/loso10/methods/baseline:kriging/r2|.3f}} there against the model's {{audit_reproduction.json:protocols/loso10/methods/rf80/r2|.3f}} (kriging minus model, paired 95% interval {{audit_reproduction.json:protocols/loso10/paired/baseline:kriging/r2/ci95|ci+.3f}}). With no sensor within 50 km the model scores {{v4_main.json:protocols/block_b50/methods/rf80/r2|.2f}} ({{v4_main.json:protocols/block_b50/methods/rf80/ci95/r2|ci.2f}}) and kriging {{v4_main.json:protocols/block_b50/methods/baseline:kriging/r2|.2f}} | Headline replaced by the distance curve and the score at EPA monitors; LOSO kept as a labelled diagnostic |
| The calibrated map beat "interpolating the monitors alone (MAE 2.18 / 2.50)" | Holds, with a correction | That baseline was tuned on a coarse grid. Tuned on a finer one it scores {{monitor_baseline_tuning.json:choices/fine_grid/protocols/P1/monitors_only_mae|.2f}} / {{monitor_baseline_tuning.json:choices/fine_grid/protocols/P2/monitors_only_mae|.2f}}; the map's lead becomes {{monitor_baseline_tuning.json:choices/fine_grid/protocols/P1/shipped_minus_monitors_only|+.2f}} ({{monitor_baseline_tuning.json:choices/fine_grid/protocols/P1/ci95_resampling_monitors|ci+.2f}}) and {{monitor_baseline_tuning.json:choices/fine_grid/protocols/P2/shipped_minus_monitors_only|+.2f}} ({{monitor_baseline_tuning.json:choices/fine_grid/protocols/P2/ci95_resampling_monitors|ci+.2f}}) ug/m3, intervals resampling whole monitors | README corrected |
| It beat the EPA PurpleAir humidity correction "alone or combined with the same residual surface" | Holds, with a correction | Fed the sensor's own humidity where it exists, and a fitted estimate of it elsewhere, the formula alone scores {{epa_formula_recheck.json:variants/onboard_else_line/protocols/P1/methods/M1_eq4/mae|.2f}}, still well behind the map's {{epa_formula_recheck.json:variants/onboard_else_line/protocols/P1/methods/SHIPPED/mae|.2f}}. Against formula plus surface the map leads under every humidity input, but with one monitor held out the lead is inside the monitor-to-monitor noise for outdoor humidity ({{epa_formula_recheck.json:variants/outdoor/protocols/P1/differences/SHIPPED_minus_M5/ci95_site_clusters|ci+.3f}}) and for the fitted humidity line ({{epa_formula_recheck.json:variants/line/protocols/P1/differences/SHIPPED_minus_M5/ci95_site_clusters|ci+.3f}}) | README corrected |
| "A training sensor's nearest other sensor is a median 3.6 km away" | Holds, with a correction | 3.6 is the figure the trainer prints: every sensor in the table before its sensor QC ({{data_checks.json:nearest_sensor_km_median/production_table/sensors_before_sensor_qc|int}}, in Texas or not) to the nearest other one, {{data_checks.json:nearest_sensor_km_median/production_table/every_sensor_before_sensor_qc_as_the_trainer_prints_it|.2f}} km. For the Texas training sensors, to the sensors the model can use, it is {{data_checks.json:nearest_sensor_km_median/production_table/texas_target_to_any_screened_sensor|.1f}} km per sensor, {{data_checks.json:nearest_sensor_km_median/production_table/texas_target_rows_to_any_screened_sensor|.1f}} km over sensor-days, and {{data_checks.json:nearest_sensor_km_median/production_table/texas_target_rows_to_screened_sensor_reporting_that_day|.1f}} km to the nearest sensor that reported the same day, the neighbour a leave-one-sensor-out fold keeps | README corrected |
| "The 8-8-26 retrain still contains 39,105 of these rows" | Holds, with a correction | Matching by sensor and day finds {{pipeline/training_table_v4.report.json:legacy/legacy_rows_dropped|,d}}; {{pipeline/training_table_v4.report.json:legacy/match_by_value_alone_would_drop|,d}} is the count when matching by value alone, which also catches {{pipeline/training_table_v4.report.json:legacy/refetched_rows_equal_to_legacy_value}} refetched readings of 0 | Fixed in the D3 commit; README sentence corrected |
| Environmental-justice disparities in predicted PM2.5 across demographic quintiles, with intervals | Not supported as stated | The intervals treat each of the census tracts as independent, and the model is not shown to rank places correctly: at EPA monitors the correlation of its site means with the monitors' is {{v4_main.json:protocols/epa_monitors/buffers/0/methods/rf80/raw/site_mean_r|.2f}} ({{v4_main.json:protocols/epa_monitors/buffers/0/methods/rf80/raw/ci95/site_mean_r|ci.2f}}), against {{v4_main.json:protocols/epa_monitors/buffers/0/methods/baseline:epa_idw/raw/site_mean_r|.2f}} for interpolating the other monitors | Caveat added in the README; a county-clustered interval is still to be computed |
| "+2.6 ug/m3 above 46 EPA monitors (MAE 3.15)", "24 of 25 sites" matched greedy, legacy rows fit "0.54 x ATM + 1.6" | No source | None of these is in a stored output. The nearest stored figure for the last one is a ratio of means of {{pipeline/training_table_v4.report.json:legacy/same_sensor_day_legacy_vs_raw/ratio_of_means|.2f}} | Listed |
| The calibration backtest's test period is "held out" | Holds, with a correction | It is held out from the calibration's tuning, not from the model, which was trained on those days. A model trained only through 2024 scores raw MAE {{v4_main.json:protocols/epa_monitors/buffers/0/methods/rf80/raw/mae|.2f}} on the same monitor-days | Said in the README block |

## Live site text (served from `main`; not edited here)

Changing what the live map serves waits for the authors (Gate B). Flagged:

- Nothing on the page says the map under-reads smoke and dust days. In the
  backtest the calibrated map shows a truly High monitor-day as High
  {{pipeline/calibration_backtest/results/review_checks.json:categories/P1/shipped/high_hit_rate|pct0}} of the time with one monitor held out and {{pipeline/calibration_backtest/results/review_checks.json:categories/P2/shipped/high_hit_rate|pct0}} with
  every monitor within 50 km held out.
- The health advice for the High band uses the wording EPA reserves for its
  Unhealthy category, at concentrations EPA rates Moderate.
- The page says the weather and aerosol inputs update every 6 hours. The live
  server's log bears that out for weather (the weather grid was applied in all
  {{promotion_check.json:sources/live_server_log/snapshots}} snapshots from {{promotion_check.json:sources/live_server_log/first}} to
  {{promotion_check.json:sources/live_server_log/last}}); whether the aerosol grid was applied is not logged.
- The sidebar says "Live sensor data" while it shows the saved copy drawn
  during a cold start, because the badge reads the saved copy's own data
  sources (`frontend/src/components/SidePanel.jsx`).

## AGU abstract (submitted: flagged, not edited)

Checked by `python -m pipeline.validation.placement_claims` (results in
`placement_claims.json`; the past day's PM2.5 field is not stored, so two
stand-in fields are used and each pair of values below is one per field).

| Claim | Status | Evidence |
|---|---|---|
| "776 qubits" | Does not hold | No quantum hardware or simulator was ever used: the solver is classical simulated annealing over {{placement_claims.json:current_solver/flat/binary_variables}} binary variables ({{placement_claims.json:legacy_solver/flat/binary_variables}} before October). No commit's code ever contained the word "qubit" ({{placement_claims.json:history/qubit/commits_whose_code_adds_or_removes_it}} commits; the control word appears in {{placement_claims.json:history/control_the_annealer_class/commits_whose_code_adds_or_removes_it}}) |
| "0.864 approximation ratio" | No source | No code computes one ({{placement_claims.json:history/approximation_ratio/commits_whose_code_adds_or_removes_it}} commits). Against the exact optimum of its own objective, the delivered answer scores {{placement_claims.json:current_solver/flat/pool_optimum/ratio_delivered_to_optimum|.2f}} and the best raw annealing sample {{placement_claims.json:current_solver/flat/pool_optimum/ratio_best_raw_annealing_sample_to_optimum|.2f}} |
| Coverage "55.2% to 63.7%" | Holds only for a retired input | Reproduced exactly ({{placement_claims.json:existing_coverage/legacy_240_list/share_covered|pct1}} to {{placement_claims.json:legacy_solver/idw_of_recent_sensor_means/share_covered_after|pct1}}) by the old solver on the old 240-sensor list, which held four metros only. The current sensor list already covers {{placement_claims.json:existing_coverage/current_list/share_covered|pct1}}; the current solver takes it to {{placement_claims.json:current_solver/flat/share_covered_after|pct1}} and {{placement_claims.json:current_solver/idw_of_recent_sensor_means/share_covered_after|pct1}} |
| Sites at a mean "94.9" demographic-index percentile | No source | {{placement_claims.json:legacy_solver/flat/mean_demographic_index_percentile_of_sites|.1f}} and {{placement_claims.json:legacy_solver/idw_of_recent_sensor_means/mean_demographic_index_percentile_of_sites|.1f}} on the old path, {{placement_claims.json:current_solver/flat/mean_demographic_index_percentile_of_sites|.1f}} and {{placement_claims.json:current_solver/idw_of_recent_sensor_means/mean_demographic_index_percentile_of_sites|.1f}} now. The index is part of the selection score, so a high value is built in |
| "4.6 times" | No source | No code defines it. The nearest quantity, new tracts covered in the highest over the lowest demographic quartile, is {{placement_claims.json:legacy_solver/flat/ratio_highest_to_lowest_quartile|.1f}} and {{placement_claims.json:legacy_solver/idw_of_recent_sensor_means/ratio_highest_to_lowest_quartile|.1f}} on the old path, {{placement_claims.json:current_solver/flat/ratio_highest_to_lowest_quartile|.1f}} and {{placement_claims.json:current_solver/idw_of_recent_sensor_means/ratio_highest_to_lowest_quartile|.1f}} now |

## XAI paper, URTC 2026 (submitted 9 Aug 2026: flagged, not edited)

- It quotes LOSO R² 0.7134 as the model's accuracy: see the first README row.
- The rows it explains include the legacy 2025 rows whose PM2.5 is on another
  scale (defect D3) and weather whose source tracks which sensor a row comes
  from (defect D4).
- Its "RMSE 4.21 and MAE 2.61" come from an ablation arm under a leakier
  protocol, not from the deployed model.
- Its equity disparities carry the interval problem of the README row above.

## Other published material (flagged, not edited)

- The landing site and the title of the provisional patent filing call the
  method "Quantum Annealing Based". The method is classical simulated
  annealing; by the project's own later account it behaved as a greedy sort
  at the filing date.
- The retired AQNet repository's README claims a "-4.5 ug/m3 Texas bias" for
  the national PurpleAir correction. Its calibration code gave the correction
  outdoor humidity and its PurpleAir table holds the legacy 2025 rows. A
  branch, `retired-readme-note`, marks the project retired and the claim as
  under review. It is not merged into that repository's main branch.

## Code comments (fixed on this branch, commit 9992e5a)

- `backend/calibration.py` said the shipped calibration "beat every other
  candidate ... with day-bootstrap 95% CIs that exclude zero". Resampling
  whole monitors, several of those comparisons include zero (see the second
  and third README rows). The comment now says which leads are within the
  noise.
- `pipeline/03_train_enhanced.py` cited "measured" gains that are in no stored
  output. Each comment now names the stored output it comes from, or says
  that none holds it.
