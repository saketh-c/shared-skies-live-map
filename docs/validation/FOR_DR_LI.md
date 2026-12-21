# For Dr. Yunyao Li: what we found after your review

You told us our validation leaked. It did. Our headline score, R² 0.7134, held out one sensor at a time while the nearest sensor reporting the same day, a median 5.1 km away, stayed in training and in the model's inputs. It measured how well the map copies nearby sensors.

We rebuilt the test: whole regions are held out, and every sensor within a set distance of them is dropped from training and from the inputs. The figure shows skill against that distance.

<img src="figures/r2_vs_distance.png" alt="R² on held-out sensors against the distance to the nearest sensor" width="65%">

**What it says.**

- Ordinary kriging of the same sensors scores at least as well as the model at every distance, on all five block layouts we tried: R² 0.71 against 0.69 next to other sensors (0 km), 0.62 against 0.60 at 50 km, 0.51 against 0.42 at 150 km.
- The deployed model, retrained the same way, scores 0.65 at 25 km and 0.58 at 50 km, the same within the noise as inverse-distance interpolation of the sensors (0.65 and 0.59). 80% of Texans live within 25 km of a sensor.
- At EPA monitors, after calibration, the map's error is 2.08 µg/m³ with each monitor left out and 2.36 with every monitor within 50 km left out. Interpolating the monitors alone does about as well.

Repairing the data changed skill by less than the noise. Sensor interpolation as an input helped a little (+0.021 R² at 50 km); a forest with it beats the deployed model at EPA monitors (2.05 against 2.08 µg/m³) and at 25 and 50 km. The live map is unchanged. Full report: `docs/validation/REPORT.md`.

**Three questions for you.**

1. Far from sensors, where a model should earn its place, ours does not. Would you share daily CMAQ PM2.5 for Texas, 2023 to 2025, to test whether it beats kriging at 50 km and beyond?
2. MAIAC aerosol reached the archive a median 38 hours after the day ended. Is there a satellite product fast enough for a map of today that you would trust over Texas?
3. Would you help design a prospective hotspot test in Dallas-Fort Worth? It needs about 23 pairs of sites (`docs/collab/HOTSPOT_TEST_DRAFT.md`). Which maps should it compare?
