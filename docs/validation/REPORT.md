# Validation report: Shared Skies live map

December 2026, branch `validation-rebuild`. Nothing on the live site has changed.

**Summary.** The map's accuracy was reported with a test that keeps every nearby sensor in training. With whole regions held out, the deployed recipe scores R² 0.65 when no sensor is within 25 km and 0.58 within 50 km, the same within the noise as inverse-distance interpolation of the same sensors (interpolation minus model -0.001 [-0.012 to +0.008] and +0.002 [-0.013 to +0.017]). On the repaired table, ordinary kriging scores at least as well as a single forest at every distance from 0 to 150 km, and the calibrated map's lead over interpolating the EPA monitors alone is within monitor-to-monitor noise. Repairing the data changed skill by less than the noise. In the promotion check (Phase 8), a forest with the interpolation input, trained on the repaired table, beat the deployed model at EPA monitors and at 25 and 50 km (last two rows) using less memory (peak 254 against 442 MB on a laptop). Replacing the live model is the authors' decision (Gate B); `models/` is unchanged.

## What was wrong, and what changed

- **D1.** Leave-one-sensor-out (LOSO) had no buffer. Now: block tests with buffers of 0 to 150 km; LOSO is a labelled diagnostic.
- **D2.** No test held out place and time together. Now: the same tests, trained through 2024 and scored on 2025 on.
- **D3.** 2025 rows from a legacy file on another PM2.5 scale. Now: dropped from the repaired table, `pipeline/training_table_v4.parquet`.
- **D4.** The weather source varied by sensor, so it identified sensors. Now: one source for all rows.
- **D5.** The EPA humidity correction was fed outdoor humidity. Now: re-run with the sensor's own humidity where recorded.
- **D6.** Boosters stopped early on the last 10% of rows, the latest days. That scores at least as well as stopping on held-out sensors (below), which the trainer now does.
- **D7.** The four-model blend was never compared with its parts. Now: Phase 3 chose one forest by a preregistered rule.
- **D8.** "Interpolating the monitors alone" was tuned on a coarse grid. Now: retuned on a fine grid.
- **D9.** The raw-scale refetch stopped at 200 of 505 sensors. Still open: it needs PurpleAir points (Gate A).

## Before and after

R² is on held-out Texas sensors; MAE is in µg/m³ at Texas EPA monitors from January 2025 to March 2026. Brackets are paired 95% intervals resampling sensors (R²) or monitors (MAE).

| Measure | Before | After |
|---|---|---|
| Headline accuracy (D1) | LOSO R² 0.7134 | Deployed recipe, R² 0.651 [0.616 to 0.682] at 25 km, 0.584 [0.547 to 0.613] at 50 km |
| Place and time out (D2), forest, 50 km | not measured | R² 0.555 [0.505 to 0.598] |
| Kriging minus forest, repaired table | not measured | +0.027 [+0.014 to +0.039] at 50 km; +0.017 [+0.006 to +0.027] with no buffer |
| Legacy rows dropped (D3), 50 km | R² 0.592 | 0.595, change +0.0026 [-0.0004 to +0.0054] |
| One weather source (D4), 50 km | R² 0.595 | 0.595, change +0.0003 [-0.0009 to +0.0014] |
| Early stopping (D6), LightGBM, 50 km, production / repaired | latest days, as deployed: R² 0.549 / 0.543 | held-out sensors: 0.542 / 0.535; latest days minus held-out sensors +0.007 [+0.001 to +0.012] / +0.008 [-0.002 to +0.017] |
| Blend vs one forest (D7), 50 km | blend R² 0.597 | forest 0.595; forest minus best model -0.0024 [-0.0097 to +0.0052] |
| EPA correction alone, one monitor out (D5) | MAE 4.14 (outdoor humidity) | 3.31 (the sensor's own where recorded); map 2.08 |
| Map minus correction plus surface, one monitor out (D5) | -0.080 [-0.166 to +0.002] | -0.110 [-0.198 to -0.026] |
| Monitors alone (D8), MAE one out / 50 km out | 2.18 / 2.50 | 2.13 / 2.44; map's lead -0.06 [-0.15 to +0.03] / -0.08 [-0.17 to +0.02] |
| Interpolation as an input (Phase 4), 50 km | forest R² 0.595 | 0.616, gain +0.021 [+0.018 to +0.024]; at monitors MAE -0.067 [-0.094 to -0.042] |
| Promotion (Phase 8), MAE one out / 50 km out | deployed 2.077 / 2.363 | candidate 2.050 [-0.048 to -0.007] / 2.332 [-0.052 to -0.010] (intervals are of the change) |
| Promotion (Phase 8), R² at 25 / 50 km, shared rows | deployed 0.650 / 0.594 | candidate 0.673 [+0.016 to +0.028] / 0.622 [+0.023 to +0.033] |

## What did not help

- **Repairing the data and the trainer** moved skill by less than the noise (rows above). The repairs stand: the deployed model learned from two PM2.5 scales and from sensor-identifying weather.
- **The blend.** One 80-tree forest is within the noise of the best model at 50 km. The deployed LightGBM and XGBoost use Huber-type losses, which scored below squared error (LightGBM -0.045 [-0.057 to -0.032]).
- **Other Phase 4 inputs.** Roads, point sources, elevation, impervious surface, population density, all five together, no latitude and longitude, a residual target: none passed (gains at 50 km -0.019 to +0.003). EJScreen source proximity, information only and kept out of the model: +0.0009 [-0.0025 to +0.0042].
- **Satellite aerosol (MAIAC)** reached the archive a median 38 hours after the day ended (39% within a day): research only, not tested.

## What is still unknown

- **D9.** 325 sensors (219 in Texas) hold only values from the May pull; refetching them costs 469,456 to 759,600 PurpleAir points.
- **Far from sensors**, whether CMAQ beats kriging (the adapter is ready for Dr. Li's grids), and whether serving kriging holds up at EPA monitors (not backtested).
- **Hotspots between sensors.** The prospective design (`docs/collab/HOTSPOT_TEST_DRAFT.md`) needs about 23 site pairs for 80% power if the better map wins 80% of them.
- **Also open:** county-clustered environmental-justice intervals; whether the live server applies the aerosol grid (not logged; the weather grid was, in all 120 logged snapshots).
