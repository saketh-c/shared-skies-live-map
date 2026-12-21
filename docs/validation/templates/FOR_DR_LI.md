<!-- output: docs/validation/FOR_DR_LI.md -->
<!-- literals: 0.7134 0 25 50 150 2023 2025 65 -->
<!-- template: one page, plain language. 0.7134 is the published score being corrected; the distances
and years name the tests and the data asked for; 65% is the figure's display width. -->
# For Dr. Yunyao Li: what we found after your review

You told us our validation leaked. It did. Our headline score, R² 0.7134, held out one sensor at a time while the nearest sensor reporting the same day, a median {{data_checks.json:nearest_sensor_km_median/production_table/texas_target_rows_to_screened_sensor_reporting_that_day|.1f}} km away, stayed in training and in the model's inputs. It measured how well the map copies nearby sensors.

We rebuilt the test: whole regions are held out, and every sensor within a set distance of them is dropped from training and from the inputs. The figure shows skill against that distance.

<img src="figures/r2_vs_distance.png" alt="R² on held-out sensors against the distance to the nearest sensor" width="65%">

**What it says.**

- Ordinary kriging of the same sensors scores at least as well as the model at every distance, on all five block layouts we tried: R² {{v4_main.json:protocols/block_b0/methods/baseline:kriging/r2|.2f}} against {{v4_main.json:protocols/block_b0/methods/rf80/r2|.2f}} next to other sensors (0 km), {{v4_main.json:protocols/block_b50/methods/baseline:kriging/r2|.2f}} against {{v4_main.json:protocols/block_b50/methods/rf80/r2|.2f}} at 50 km, {{v4_main.json:protocols/block_b150/methods/baseline:kriging/r2|.2f}} against {{v4_main.json:protocols/block_b150/methods/rf80/r2|.2f}} at 150 km.
- The deployed model, retrained the same way, scores {{promotion_current_model.json:protocols/block_b25/methods/blend4_deployed/r2|.2f}} at 25 km and {{promotion_current_model.json:protocols/block_b50/methods/blend4_deployed/r2|.2f}} at 50 km, the same within the noise as inverse-distance interpolation of the sensors ({{promotion_current_model.json:protocols/block_b25/methods/baseline:idw/r2|.2f}} and {{promotion_current_model.json:protocols/block_b50/methods/baseline:idw/r2|.2f}}). {{population_distance_v4.json:share_within_km/25|pct0}} of Texans live within 25 km of a sensor.
- At EPA monitors, after calibration, the map's error is {{pipeline/calibration_backtest/results/verify_shipped.json:tables/test/P1/SHIPPED/mae|.2f}} µg/m³ with each monitor left out and {{pipeline/calibration_backtest/results/verify_shipped.json:tables/test/P2/SHIPPED/mae|.2f}} with every monitor within 50 km left out. Interpolating the monitors alone does about as well.

Repairing the data changed skill by less than the noise. Sensor interpolation as an input helped a little ({{phase4_configurations.json:configurations/idw_input/sensors/block_b50/minus_reference/r2/diff|+.3f}} R² at 50 km); a forest with it beats the deployed model at EPA monitors ({{promotion_check.json:candidates/rf80_idw_v4/backtest_vs_deployed/P1/test_texas_shipped/mae_candidate|.2f}} against {{promotion_check.json:candidates/rf80_idw_v4/backtest_vs_deployed/P1/test_texas_shipped/mae_deployed|.2f}} µg/m³) and at 25 and 50 km. The live map is unchanged. Full report: `docs/validation/REPORT.md`.

**Three questions for you.**

1. Far from sensors, where a model should earn its place, ours does not. Would you share daily CMAQ PM2.5 for Texas, 2023 to 2025, to test whether it beats kriging at 50 km and beyond?
2. MAIAC aerosol reached the archive a median {{satellite_latency.json:hours_after_day_end/median|.0f}} hours after the day ended. Is there a satellite product fast enough for a map of today that you would trust over Texas?
3. Would you help design a prospective hotspot test in Dallas-Fort Worth? It needs about {{hotspot_power.json:C_power/pairs_for_a_sign_test/0.8/pairs}} pairs of sites (`docs/collab/HOTSPOT_TEST_DRAFT.md`). Which maps should it compare?
