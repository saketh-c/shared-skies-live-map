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
| "Honest leave-one-sensor-out (LOSO) CV R² = 0.7134" as the accuracy of the map | Holds as a number, wrong as a headline | Under LOSO every other sensor stays, a few km away. Kriging of the same sensors scores R² 0.714 there against the model's 0.713 (kriging minus model, paired 95% interval -0.007 to +0.007). With no sensor within 50 km the model scores 0.60 (0.56 to 0.63) and kriging 0.62 | Headline replaced by the distance curve and the score at EPA monitors; LOSO kept as a labelled diagnostic |
| The calibrated map beat "interpolating the monitors alone (MAE 2.18 / 2.50)" | Holds, with a correction | That baseline was tuned on a coarse grid. Tuned on a finer one it scores 2.13 / 2.44; the map's lead becomes -0.06 (-0.15 to +0.03) and -0.08 (-0.17 to +0.02) ug/m3, intervals resampling whole monitors | README corrected |
| It beat the EPA PurpleAir humidity correction "alone or combined with the same residual surface" | Holds, with a correction | Fed the sensor's own humidity where it exists, and a fitted estimate of it elsewhere, the formula alone scores 3.31, still well behind the map's 2.08. Against formula plus surface the map leads under every humidity input, but with one monitor held out the lead is inside the monitor-to-monitor noise for outdoor humidity (-0.166 to +0.002) and for the fitted humidity line (-0.135 to +0.010) | README corrected |
| "A training sensor's nearest other sensor is a median 3.6 km away" | Holds, with a correction | 3.6 is the figure the trainer prints: every sensor in the table before its sensor QC (467, in Texas or not) to the nearest other one, 3.60 km. For the Texas training sensors, to the sensors the model can use, it is 3.4 km per sensor, 3.8 km over sensor-days, and 5.1 km to the nearest sensor that reported the same day, the neighbour a leave-one-sensor-out fold keeps | README corrected |
| "The 8-8-26 retrain still contains 39,105 of these rows" | Holds, with a correction | Matching by sensor and day finds 39,101; 39,105 is the count when matching by value alone, which also catches 4 refetched readings of 0 | Fixed in the D3 commit; README sentence corrected |
| Environmental-justice disparities in predicted PM2.5 across demographic quintiles, with intervals | Not supported as stated | The intervals treat each of the census tracts as independent, and the model is not shown to rank places correctly: at EPA monitors the correlation of its site means with the monitors' is 0.11 (-0.36 to 0.63), against 0.71 for interpolating the other monitors | Caveat added in the README; a county-clustered interval is still to be computed |
| "+2.6 ug/m3 above 46 EPA monitors (MAE 3.15)", "24 of 25 sites" matched greedy, legacy rows fit "0.54 x ATM + 1.6" | No source | None of these is in a stored output. The nearest stored figure for the last one is a ratio of means of 0.72 | Listed |
| The calibration backtest's test period is "held out" | Holds, with a correction | It is held out from the calibration's tuning, not from the model, which was trained on those days. A model trained only through 2024 scores raw MAE 4.13 on the same monitor-days | Said in the README block |

## Live site text (served from `main`; not edited here)

Changing what the live map serves waits for the authors (Gate B). Flagged:

- Nothing on the page says the map under-reads smoke and dust days. In the
  backtest the calibrated map shows a truly High monitor-day as High
  51% of the time with one monitor held out and 40% with
  every monitor within 50 km held out.
- The health advice for the High band uses the wording EPA reserves for its
  Unhealthy category, at concentrations EPA rates Moderate.
- The page says the weather and aerosol inputs update every 6 hours. The live
  server's log bears that out for weather (the weather grid was applied in all
  120 snapshots from 2026-11-03T04:15:22.728240+00:00 to
  2026-12-20T19:17:03.380046+00:00); whether the aerosol grid was applied is not logged.
- The sidebar says "Live sensor data" while it shows the saved copy drawn
  during a cold start, because the badge reads the saved copy's own data
  sources (`frontend/src/components/SidePanel.jsx`).

## AGU abstract (submitted: flagged, not edited)

Checked by `python -m pipeline.validation.placement_claims` (results in
`placement_claims.json`; the past day's PM2.5 field is not stored, so two
stand-in fields are used and each pair of values below is one per field).

| Claim | Status | Evidence |
|---|---|---|
| "776 qubits" | Does not hold | No quantum hardware or simulator was ever used: the solver is classical simulated annealing over 192 binary variables (194 before October). No commit's code ever contained the word "qubit" (0 commits; the control word appears in 4) |
| "0.864 approximation ratio" | No source | No code computes one (0 commits). Against the exact optimum of its own objective, the delivered answer scores 1.00 and the best raw annealing sample 0.91 |
| Coverage "55.2% to 63.7%" | Holds only for a retired input | Reproduced exactly (55.2% to 63.7%) by the old solver on the old 240-sensor list, which held four metros only. The current sensor list already covers 70.1%; the current solver takes it to 73.4% and 73.7% |
| Sites at a mean "94.9" demographic-index percentile | No source | 82.6 and 81.8 on the old path, 89.2 and 90.6 now. The index is part of the selection score, so a high value is built in |
| "4.6 times" | No source | No code defines it. The nearest quantity, new tracts covered in the highest over the lowest demographic quartile, is 5.5 and 5.1 on the old path, 5.6 and 5.8 now |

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
