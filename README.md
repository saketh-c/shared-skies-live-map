# Shared Skies Initiative - Real-Time Map

Real-time PM2.5 air quality predictions for every census tract in Texas.

## What it does

The app displays a live map of model-estimated ground-level PM2.5 (24-hour average) across all 6,896 Texas census tracts. A background loop on the server refreshes the PurpleAir sensor feed every 15 minutes, whether or not anyone is viewing the map, and recomputes every tract's prediction right after each refresh, from those readings plus current weather, CAMS aerosol data and NOAA smoke polygons. Each cycle the raw model output is then calibrated to the EPA AirNow regulatory monitors in and around Texas (see Calibration to EPA monitors), and the map can overlay those monitors and the PurpleAir sensors themselves. The page polls for new predictions every 5 minutes while its tab is visible and shows how old the data is ("Updated N min ago"). A second tab proposes sites for 25 new low-cost sensors, chosen by a quantum-inspired optimizer that runs classical simulated annealing (see Sensor placement).

<!-- validation:start -->
## How accurate it is

Two tests, both on data the model was not fit to. The scripts that produce every number below are in `pipeline/validation/` and `pipeline/calibration_backtest/`; the method, the preregistered rules and the full results are in `docs/validation/`.

**Away from sensors.** Whole regions of Texas sensors are held out, and every sensor within a set distance of a held-out one is removed from training and from the model's inputs. Retrained this way on its own table, the deployed recipe scores R² 0.65 (0.62 to 0.68) when no sensor is within 25 km and 0.58 (0.55 to 0.61) when none is within 50 km (95% intervals, resampling sensors). The figure shows the same test at every distance for a single 80-tree forest on the repaired training table. Ordinary kriging of the same sensors does at least as well at every distance: at 50 km it scores 0.62 against the forest's 0.60 (difference +0.027, interval +0.014 to +0.039), and the forest beat it on 0 of the five block layouts tried. 80% of Texans live within 25 km of a sensor, where the curve is highest.

![R² against the distance to the nearest sensor](docs/validation/figures/r2_vs_distance.png)

**At EPA monitors.** After calibration to the AirNow monitors, the map's MAE at Texas monitors from January 2025 to March 2026 (22,860 monitor-days) is 2.08 µg/m³ when each monitor is left out of its own fit and 2.36 when every monitor within 50 km is left out. Interpolating the monitors alone, tuned on the same years, scores 2.13 and 2.44: the map's lead (-0.06 and -0.08 µg/m³; intervals -0.15 to +0.03 and -0.17 to +0.02, resampling monitors) is within monitor-to-monitor noise. Before calibration the model reads +0.89 µg/m³ high there (MAE 4.11). That period is held out from the calibration's tuning, not from the deployed model, which was trained on it; a forest trained only through 2024 has an uncalibrated MAE of 4.13 on the same monitor-days.

**Diagnostic, not an accuracy claim.** The leave-one-sensor-out R² of 0.7134 that this README used to lead with keeps every other sensor, a median 3.4 km away, in training and in the inputs. It measures interpolation between close neighbours, which kriging also does well: under the same protocol on the same table, kriging scores 0.714 and an 80-tree forest 0.713.
<!-- validation:end -->

## How it works

**Model:** A 4-model ML ensemble (Random Forest, LightGBM, XGBoost, CatBoost) trained on 285,798 daily readings from 310 in-Texas PurpleAir sensors (2021-01-01 to 2026-05-01). Blend weights are simplex-optimized via GroupKFold-over-sensors cross-validation; XGBoost ends up with zero weight, so the deployed blend is RF / LightGBM / CatBoost. Its accuracy is under How accurate it is, above. (The scores in the ablation table under Methodology come from a 10-fold GroupKFold protocol; they compare feature sets and are not accuracy figures.)

**Features (30 total):** same-day PurpleAir neighbor averages within 25, 50 and 100 km (the dominant inputs), daily weather (temperature, humidity, daily-max wind, surface pressure, precipitation; Open-Meteo or NASA POWER in training, Open-Meteo live), NOAA HMS smoke, CAMS aerosol optical depth and PM2.5, geographic features (latitude/longitude, distance to coast, distance to nearest training sensor), and calendar encodings on the UTC day. No EPA EJScreen variable is a model input; see Methodology.

**Live inference:** Each cycle takes the latest PurpleAir readings (the 24-hour rolling `pm2.5_24hour` value per sensor), rebuilds the neighbor features with the same BallTree code and radii as training, adds the cached weather, CAMS and smoke inputs, and runs the ensemble over all tracts. Serving follows the training pipeline closely but not exactly: weather is sampled on a 1° grid rather than at each point, and the PurpleAir value is a trailing 24 hours rather than a UTC calendar day.

**Calibration to EPA monitors:** Raw PurpleAir sensors read high (humidity inflates them further), and the model passes their scale straight through (How accurate it is gives its bias at the monitors). So every cycle, after the model runs, `backend/calibration.py` fits a correction to the latest 24-hour means of the EPA AirNow monitors (`backend/airnow.py`, public hourly files, about 70 reporting sites in the PurpleAir bounding box) and applies it to every tract and to the PurpleAir dots. The model itself and its inputs are unchanged; this is post-processing only. The method (`fixslope+kernel_v1`) is `max(a + 0.30 × model + c(p), 0)`: the slope 0.30 is fixed, the intercept `a` is the median of `truth − 0.30 × model` over the monitors (the only parameter fitted each cycle), and `c(p)` is a Gaussian-kernel surface of the monitor residuals (length 200 km, shrinkage 0.5) that fades to the statewide line far from any monitor. It needs at least 10 monitors and an intercept between 0.5 and 30 µg/m³; when a cycle cannot fit, the last good fit is reused for up to 24 hours, after which the map is served uncalibrated and says so (`calibration.applied: false`). Each response carries a `calibration` block with the fit's leave-one-out accuracy at the monitors, and every tract keeps the raw model value as `pm25_model`. `GET /api/live/sensors` returns the PurpleAir sensors (raw and calibrated) and the AirNow monitors (measured mean, map value, leave-one-out map value, raw model value; the map value is null for out-of-state monitors more than 25 km from any Texas tract, where the map draws nothing) behind the current cycle.

The method was chosen by a backtest against EPA AQS final data: 1,247 days (2023-01-01 to 2026-05-31) of the production model's raw output at every monitor site, with the slope, kernel length and shrinkage tuned on 2023-2024 only and every candidate fit per day on that day's monitors. On the held-out 2025-01 to 2026-03 period (22,860 Texas monitor-days at 58 sites):

| | MAE (µg/m³) | Bias | r |
|---|---|---|---|
| Raw model | 4.11 | +0.89 | 0.43 |
| Calibrated, each monitor left out of its own fit | 2.08 | −0.10 | 0.80 |
| Calibrated, every monitor within 50 km left out | 2.36 | −0.48 | 0.61 |

<!-- validation_calibration:start -->
It scored a lower MAE than per-day fitted lines (Theil-Sen, Huber) and than the EPA PurpleAir humidity correction alone (the AirNow Fire and Smoke piecewise form, which is Barkjohn 2021 below 30 µg/m³), which scores 3.31 with one monitor left out when fed each sensor's own humidity. Three of its leads are within monitor-to-monitor noise once the comparisons are made fairly: over the other line-plus-residual-surface variants; over that humidity correction combined with the same residual surface, with one monitor left out, when the correction is fed outdoor humidity (interval -0.166 to +0.002 µg/m³) or the sensor humidity predicted from it by a fitted line (-0.135 to +0.010); and over interpolating the monitors alone. The backtest first reported that last baseline at MAE 2.18 and 2.50 in the two protocols, tuned on a coarse grid; tuned on a finer one it scores 2.13 and 2.44. Against a correction fed each sensor's own humidity, and with every monitor within 50 km left out, the lead holds. The scripts and the full report are in `pipeline/calibration_backtest/`, the rechecks in `docs/validation/`, and the limitations under Known limitations.
<!-- validation_calibration:end -->

**Refresh schedule** (server side, one background loop, independent of traffic):

| Input / output | Interval | Notes |
|---|---|---|
| PurpleAir sensors | 15 min (`PURPLEAIR_CACHE_TTL_MIN`) | On failure, retries after 5 and 10 min, then every 15 min. Readings older than 180 min (`PURPLEAIR_MAX_AGE_MIN`) stop counting as live and predictions fall back to per-sensor climatology. |
| Tract predictions | right after each PurpleAir refresh, and at least every 15 min | Encoded once per compute and served with an ETag, so unchanged polls get a 304. |
| Open-Meteo weather grid and CAMS air-quality grid | 6 h | Model inputs. |
| EPA AirNow hourly files | before each tract compute | A rolling 30-hour store; only new hours, and hours still filling in with late reports, are downloaded (unchanged files come back as 304s). Most Texas (TCEQ) monitors report in one batch over an hour late, so the newest hour in the 24-hour window is usually 2 to 3 hours old. |
| Current conditions shown in the UI | 60 min (`CONDITIONS_TTL_MIN`) | National Weather Service station observations (api.weather.gov), Open-Meteo as the fallback. Display only, never a model input. A clicked tract gets its nearest station's latest observation. |
| NOAA HMS smoke | 60 min | Today's UTC file; yesterday's stands in (flagged `hms_is_proxy`) until today's is published; never older. |
| Sensor placement | 6 h (`QUANTUM_CACHE_TTL_MIN`) | |
| Browser poll | 5 min while the tab is visible | Paused while hidden; refetches on return if the data is older than 5 min. |

**Sensor placement:** The Sensors tab picks 25 new sites. Every candidate tract gets a composite score: coverage gap 30%, model error 20% (per-tract LOSO residuals; tracts without one are filled by inverse-distance weighting of nearby residuals, else the median), EPA EJScreen demographic index 30%, and current predicted PM2.5 20%. The choice is written as a QUBO (quadratic unconstrained binary optimization, the input format of quantum annealers) with an exactly-25 budget term and a penalty on pairs whose 10-mile coverage areas overlap, over about 190 geographically spread candidates (one per grid cell). It is solved by **classical** simulated annealing on the server's CPU (`dwave-neal`), then refined with feasibility-preserving swaps; no quantum hardware is involved, and "quantum-inspired" describes only the problem formulation. Sites must be at least 8 miles apart and at least 8 miles from an existing sensor (the live PurpleAir network, or the training sensor set when live data is unavailable); water tracts and tracts without an EJScreen score are excluded. On the October 2026 data the result matched a greedy ranking over the same ~190-candidate pool on 24 of 25 sites, so the annealer adds little on this instance.

## Methodology

**No EJScreen-derived variable is used as a prediction input.** Earlier versions of the model took eight EPA EJScreen features (four demographic: EJF score, % people of color, % low income, % linguistically isolated; and four physical source-proximity: traffic, Superfund, RMP, diesel PM), for 11.1% of total blended importance. All eight were removed.

The reason is that this model is used to study PM2.5 disparities across demographic groups. If a demographic variable is a model input, any disparity the model reproduces is partly an artifact of its own inputs rather than a property of the atmosphere, and feature-attribution (SHAP) results on it are not interpretable as physical findings. The four physical proximity features were dropped as well, even though they are not circular, so that no EJScreen product enters the prediction path at all.

The accuracy cost was measured, not assumed. Three arms were run on frozen folds (identical data, folds, seed, models and blend weights, varying only the feature list) under 10-fold GroupKFold over sensors on 285,798 rows / 310 sensors, with 95% CIs from a 2000-repetition per-sensor cluster bootstrap on the paired delta:

| Arm | Features | 10-fold GroupKFold R² | RMSE | MAE | ΔR² vs production | 95% CI |
|---|---|---|---|---|---|---|
| A: production | 38 | 0.71359 | 4.2146 | 2.6204 | n/a | n/a |
| B: no demographic | 34 | 0.71141 | 4.2307 | 2.6295 | +0.00218 | [−0.00315, +0.00833] |
| C: no EJScreen | 30 | 0.71407 | 4.2111 | 2.6149 | −0.00048 | [−0.00704, +0.00662] |

Both confidence intervals include zero, so neither removal is distinguishable from noise. (The absolute scores in this table are optimistic and only the deltas between arms should be compared; see Known limitations.) Arm C (the deployed configuration) has a slightly *better* point estimate than the 38-feature model and lower RMSE and MAE, and beats it in 7 of 10 folds. Removing all eight EJScreen features carries no measurable accuracy cost.

These three arms hold the blend weights **frozen** at the previous deployment's values (rf 0.6827 / lgbm 0.0079 / xgb 0 / cat 0.3094) so that the only thing varying is the feature list. That is why arm C's 0.71407 is not the same number as the deployed model's 0.7134: the deployed retrain re-optimizes its own simplex weights (rf 0.79352 / lgbm 0.070187 / xgb 0 / cat 0.136293) on the new out-of-fold predictions, and is evaluated under the 310-site LOSO protocol rather than 10-fold GroupKFold. Both protocols agree on the conclusion: the deployed 30-feature model scores **0.7134** against the previous 38-feature model's **0.7136**, a difference of −0.0002.

**Loss function.** The same retrain also switched LightGBM to `objective="huber"` and XGBoost to `objective="reg:pseudohubererror"`. PM2.5 is heavy-tailed and a squared-error objective lets a handful of smoke and dust days dominate the fit; the Huber losses bound that influence. This is disclosed here because it means the deployed model differs from its predecessor in **two** ways (feature set and loss), not one. The ablation above isolates the feature effect correctly (all three arms use the same models), but it should not be read as a full accounting of the change from the 38-feature deployment.

**Post-hoc environmental-justice analysis.** Because the model never receives a demographic variable, any disparity in its output is inferred from atmospheric measurements and geography alone. Predicting all 6,896 tracts across 365 days (2025-05-02 → 2026-05-01, mean field 8.92 µg/m³) and correlating against tract demographics afterwards:

| Demographic (EJScreen percentile) | Pearson r | Q5 − Q1 (µg/m³) | 95% CI |
|---|---|---|---|
| % low income | +0.127 | +0.719 (+8.4%) | [+0.576, +0.849] |
| EJ index | +0.088 | +0.561 (+6.4%) | [+0.416, +0.710] |
| % people of color | +0.029 | +0.370 (+4.1%) | [+0.216, +0.526] |
| % linguistically isolated | +0.003 | +0.122 (+1.4%) | [−0.043, +0.282] |

Low income shows the clearest monotonic gradient. The % people-of-color relationship is **not monotonic**: the least-POC quintile (9.01) is also elevated relative to the middle quintiles (8.67–8.75) before the most-POC quintile rises to 9.38, so Spearman (+0.124) exceeds Pearson (+0.029) by four-fold. The linguistic-isolation interval includes zero and should not be reported as a disparity. All of these intervals are probably too narrow (see Known limitations). Full results: `xai/outputs/posthoc_ej/`.

EJScreen data is still used in two places that are not model inputs: the post-hoc environmental-justice analysis (which correlates predictions against demographics *after* the fact), and the quantum sensor-placement optimizer, where prioritizing under-monitored overburdened communities is a deliberate policy choice applied downstream of the model.

Full results: `models/ablation_ejscreen.json`, per-fold log in `models/ablation_ejscreen_foldlog.txt`.

## Stack

| Layer | Tech |
|---|---|
| Frontend | React + Vite, Leaflet, i18n (EN/ES) |
| Backend | FastAPI (Python), served on Render |
| Hosting | Vercel (frontend) + Render (backend) |
| Data | PurpleAir API, EPA AirNow (calibration) and EPA AQS (backtest), National Weather Service api.weather.gov (displayed current conditions), Open-Meteo (weather, CC BY 4.0), Copernicus Atmosphere Monitoring Service via Open-Meteo Air Quality, NASA POWER (training weather), NOAA HMS, U.S. Census TIGER (EPA EJScreen: post-hoc analysis and sensor placement only, never a model input) |
| Maps and search | Stadia Maps basemap (Esri fallback), OpenStreetMap data, Photon and Nominatim geocoding |
| ML | scikit-learn, LightGBM, XGBoost, CatBoost, scipy; dimod + dwave-neal for sensor placement |

## Data notes

- The model's inputs and its raw output (`pm25_model`) are on the raw PurpleAir ATM-channel scale, the same channel as most training targets (see Known limitations for the exception). The displayed `pm25`, colors, AQI and averages use the value calibrated to EPA monitors whenever `calibration.applied` is true.
- AirNow data are preliminary and can be revised later; the backtest used final AQS data.
- Color scale: Good 0–9 µg/m³ / Moderate 9–13 / Elevated 13–17 / High 17+. The 9 µg/m³ break matches the U.S. EPA annual NAAQS (2024).
- Training sensors: 310 in-Texas PurpleAir sensors. 117 additional border-state sensors are used as same-day neighbors but excluded from training targets.

## Known limitations

<!-- validation_limits:start -->
- **Mixed PM2.5 basis in the deployed model's training targets.** 61,224 rows of its training table (59,640 of the 285,798 in-Texas training targets, 21%) are 2025 rows copied from `p2_processed.xls`. Their PM2.5 is not raw `pm2.5_atm`: on the 22,123 sensor-days that also have a raw reading, their mean is 0.72 times the raw one. The 8-8-26 retrain still holds 39,101 of them, matched by sensor and day (matching by value alone finds 39,105, because 4 refetched readings of 0 equal a legacy value). The repaired table, `pipeline/training_table_v4.parquet`, drops them and takes each sensor's weather from one source; on the 50 km test, dropping the legacy rows changed R² by +0.003 (-0.000 to +0.005). The deployed model has not been retrained on it.
- **Leave-one-sensor-out is a diagnostic, not the accuracy.** It keeps every other sensor, however close, in training and in the neighbour inputs. Per sensor, a Texas training sensor's nearest other sensor is a median 3.4 km away; over sensor-days the median is 3.8 km, and 5.1 km to the nearest one that reported the same day. Half of Texans live farther than 7.8 km from the nearest sensor. The 0.7134 score therefore measures interpolation between close neighbours; How accurate it is gives the score with every sensor within 25 or 50 km removed.
- **The model adds little to interpolating the sensors.** At every distance tested, ordinary kriging of the same PurpleAir readings scores at least as well as a forest trained on the repaired table; with no sensor within 25 or 50 km, the deployed recipe scores the same within the noise as inverse-distance interpolation of the sensors; and at EPA monitors the calibrated map's lead over interpolating the monitors alone is within noise (How accurate it is).
- **The environmental-justice intervals are probably too narrow.** The disparity intervals under Methodology treat every census tract as independent, but neighbouring tracts share the same nearby sensors and weather. An interval that resamples whole counties has not been computed. The model also ranks places only weakly: at EPA monitors the correlation of its site means with the monitors' is 0.11 (-0.36 to 0.63), against 0.71 for interpolating the other monitors.
<!-- validation_limits:end -->
- **The EJScreen ablation's absolute scores are optimistic.** `pipeline/13_ablation_ejscreen.py` uses neighbor features computed once from the full sensor pool rather than recomputed per fold, so a held-out sensor's features still include other held-out sensors' same-day readings. The R², RMSE and MAE in the ablation table are therefore higher than an honest held-out score. The deltas between arms remain comparable, because all three arms share the same features and folds.
- **The calibration compresses local contrast.** Its fixed slope of 0.30 is what the monitors support, but monitors are a mostly urban, non-random sample, so neighborhood-scale differences seen only by PurpleAir are shrunk to 30% of their raw size on the map and on the sensor dots, and cannot be validated.
- **Calibration away from monitors and on smoky days.** Far from any monitor (more than 50 km) the calibrated map catches fewer true High days than the raw model (hit rate 0.40 vs 0.49), with far fewer false alarms (precision 0.77 vs 0.24); above 25 µg/m³ both read about 21-22 µg/m³ low (raw −22.3, calibrated −21.5). In the Panhandle and South Plains the calibration lowers MAE (3.26 to 2.74) but leaves a positive bias (+2.30), because the statewide intercept is high for those cleaner cities. The 30 µg/m³ intercept rail trips when the median of (monitor − 0.30 × model) exceeds 30, which in the backtest's dust and smoke days corresponds to a median monitor of roughly 34-41 µg/m³; such a regional event would fall back to an older fit or to raw values.
- **The color bands are not a standards test.** The bands are anchored to the EPA annual standard, which is defined for reference-monitor annual means. A tract shown above 9 µg/m³ on a given day is not an exceedance of that standard.

## Deployment

The backend runs on Render's free tier (one uvicorn process, 512 MB RAM, ephemeral disk); the frontend runs on Vercel, where `frontend/vercel.json` rewrites `/api/*` to the Render service. `render.yaml` describes the service, but a service created by hand in the Render dashboard ignores it, so check the dashboard's Environment tab. Set the health check path to `/api/health`.

| Variable | Default | Purpose |
|---|---|---|
| `PURPLEAIR_API_KEY` | none (required) | PurpleAir READ key. Without it, live neighbor features are off, predictions use climatology, and `/api/health` reports `degraded`. |
| `PURPLEAIR_CACHE_TTL_MIN` | 15 | PurpleAir refresh and prediction recompute interval, in minutes. |
| `PURPLEAIR_MAX_AGE_MIN` | 180 | How old PurpleAir data may get before predictions stop treating it as live. |
| `QUANTUM_CACHE_TTL_MIN` | 360 | Sensor-placement re-solve interval. |
| `OPENMETEO_GRID_TTL_MIN` | 360 | Weather and CAMS grid refresh interval. |
| `UPSTASH_REDIS_REST_URL`, `UPSTASH_REDIS_REST_TOKEN` | unset | Persistent visit counter. Without them the count lives in SQLite and resets on every Render restart. |
| `ALLOWED_ORIGINS` | `*` | Comma-separated CORS allowlist. |
| `KEEPALIVE_URL`, `KEEPALIVE_INTERVAL` | `RENDER_EXTERNAL_URL`, 300 s | The server pings its own public `/api/health` every 5 min so the free tier does not spin it down (`.github/workflows/keep-warm.yml` also pings it from outside). |
| `SSI_SNAPSHOTS_DIR` | `backend/static/snapshots` | Where the latest inputs and results are written. On Render this disk is wiped on every restart or deploy. |
| `PYTHON_VERSION`, `MALLOC_ARENA_MAX`, `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS` | see `render.yaml` | Python version and memory settings for the 512 MB instance. |

**PurpleAir cost.** Measured on 2026-10-20, one statewide pull returned 497 sensors and cost 3,484 points. At a 15-minute refresh that is about 335,000 points a day, or about 10M points a month; the organization balance was about 400M at the time. Raising `PURPLEAIR_CACHE_TTL_MIN` lowers the cost proportionally. Each Render restart also makes one extra pull (the snapshot disk is wiped), and a local server run with the key spends points the same way.

**Cold starts.** The free instance still sleeps or restarts at times, and a cold start (boot, model load, first compute) takes a few minutes. The website does not wait for it. When the API has not answered within 4 seconds, or answers with an error, `frontend/src/App.jsx` draws the map from saved copies on `raw.githubusercontent.com` and labels it with its time. The tract shapes come from `backend/static/texas_all_tracts.geojson` on `main`. The predictions come from the `map-snapshot` tag, which `.github/workflows/map-snapshot.yml` moves to a fresh copy of `/api/texas/predictions` on every push to `main` and on a schedule. Live predictions replace the saved copy as soon as the backend answers.

**Health.** `GET /api/health` reads only in-memory state, so it is safe as the health check, and always returns HTTP 200. `status` is `degraded` when the model is not loaded, live neighbor features are not in use, or predictions are older than three refresh intervals. It also reports `purpleair_key_configured`, `live_neighbors`, `predictions_age_min`, `purpleair_age_min`, `refresh_interval_min`, `memory_rss_mb`, the calibration state (`calibration_applied`, `calibration_mae_loo`, `airnow_monitors`, `airnow_window_end`), where the displayed weather came from (`conditions_source`: `nws`, `open-meteo` or `fallback`), the model-input grid times (`weather_grid_fetched_at`, `airquality_fetched_at`) and the per-source `data_sources` block.

## Running locally

From the repo root (the folder `git clone` creates), in two terminals:

```
# Terminal 1: backend
python3 -m venv .venv && . .venv/bin/activate      # Python 3.11 or 3.12
pip install -r backend/requirements.txt
# Optional: put PURPLEAIR_API_KEY=<your READ key> in backend/.env (gitignored).
[ -f backend/.env ] && { set -a; . backend/.env; set +a; }
uvicorn backend.main:app --port 8000
```

```
# Terminal 2: frontend
cd frontend && npm ci && npm run dev               # http://localhost:5173, proxies /api to :8000
```

Without the key the backend still runs, on climatological neighbor features. With it, a local server spends PurpleAir points exactly like production, so consider a larger `PURPLEAIR_CACHE_TTL_MIN` for development.

**After a retrain** that changes the training data, re-run `pipeline/14_export_training_sensors.py` and commit `models/training_sensors.json` together with the new model: the backend computes `dist_to_nearest_sensor` from that file alone. In the same commit, update the test constants that pin the shipped model and sensor set (see Running tests).

## Running tests

From the repo root:

```
pip install -r backend/requirements.txt pytest==9.1.1 pytest-asyncio==1.4.0
python -m pytest
```

The suite is offline: it needs no PurpleAir key and mocks every outbound call. CI (`.github/workflows/ci.yml`) runs it on Python 3.11 and 3.12 and builds the frontend.

The frontend has its own unit tests (Vitest, in `frontend/src/**/*.test.js`), currently covering the AQI helpers in `utils/aqi.js` and the English/Spanish UI strings in `i18n.js` (`i18n.test.js`):

```
cd frontend && npm ci && npm test
```

CI runs them before the frontend build.

Some tests pin values that are expected to change when the model or its inputs change on purpose. A retrain, or a new `models/sensor_recent_pm.json` or `models/training_sensors.json`, moves them; a dependency bump should not. Regenerate them from the new files rather than loosening the tolerances:

- `GOLDEN_MEAN` and `GOLDEN_TRACTS` in `tests/test_model.py` (climatology-fallback predictions, checked to 1e-6; the comment there says how to recompute them);
- the 467-sensor count and the 7.80 km median and 54.0 km 90th-percentile tract-to-sensor distances in `tests/test_features.py`;
- `num_existing_sensors == 467` in `tests/test_api.py`.

## Prediction log

Render's disk is wiped on every restart, so the backend keeps no history. Instead, `.github/workflows/prediction-log.yml` runs every 3 hours (minute 17, or by hand from the Actions tab) and saves what the live map is serving. `scripts/log_snapshot.py` (Python standard library only) fetches `/api/health`, `/api/texas/predictions` and `/api/live/sensors`, retrying for up to 8 minutes while a free instance wakes, and uploads one `snapshot_<YYYYMMDDTHHMMZ>.tar.gz` (named for the predictions' `generated_at`, UTC) to the monthly prerelease `prediction-log-YYYY-MM` on this repo's Releases page. Each tarball holds `tracts.csv` (displayed `pm25`, raw `pm25_model`, category), `monitors.csv` (EPA AirNow 24-h means with the calibrated, leave-one-out and raw map values at each monitor), `sensors.csv` (PurpleAir raw and calibrated) and `meta.json` (calibration block, data sources, health). Snapshots from before `/api/live/sensors` existed have tracts only. If the backend has not recomputed since the last run, the run skips the upload; a degraded backend is still logged, and the job fails only when the backend never answered or the upload failed. The release tags are made with `GITHUB_TOKEN`, so they start no other workflow and no deploy. GitHub turns off scheduled workflows in a public repo after 60 days without repository activity, so re-enable the workflow from the Actions tab if the log goes quiet.

To merge every snapshot into analysis-ready CSVs, each with a `snapshot_time` column, plus a per-snapshot `snapshots.csv` with the live calibration accuracy:

```
python3 scripts/fetch_prediction_log.py --out-dir prediction_log      # --list to only list
```

It lists releases with the public GitHub API and downloads from the public release URLs, so no token is needed (with `GITHUB_TOKEN` set it downloads through the API instead). Downloads are cached in `prediction_log/snapshots/`, and the script exits 1 if any download failed. Keep `prediction_log/` out of git: a month of snapshots is roughly 1.7 million tract rows. For example, comparing `map_pm25_loo` and `model_pm25` with `pm25` in `monitors.csv` tracks the calibrated map's accuracy against monitors over weeks. To test the logger locally without uploading: `python3 scripts/log_snapshot.py --dry-run --out-dir /tmp/snap`.

## Structure

```
backend/      FastAPI app + prediction pipeline
frontend/     React/Vite app
pipeline/     Data pull, feature engineering, model training scripts
models/       Trained ensemble bundle + metrics
```

## Author

Saketh Chebrolu, [Shared Skies Initiative](https://sharedskiesinitiative.org/real-time-map)
