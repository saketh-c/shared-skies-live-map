<!-- output: docs/validation/PREREGISTRATION.md -->
<!-- literals: 0 1 2 3 4 5 6 7 8 9 10 11 12 15 20 24 25 47 50 95 1,000 2020 2021 2023 2024 2025 2026 -->
<!-- template: the literals are the design choices fixed before the runs (protocol distances, block and
configuration counts, seeds, resamples, interval level, refresh interval), dates, the TEMPO delays
NASA publishes (cited in the satellite section) and, in the notes at the end, the superseded MAIAC
figure quoted as it stood. Every measured number is a placeholder. -->
# Preregistration: do extra inputs add skill where there is no sensor?

This file was written and committed **before** any configuration below was run.
The commit that adds it is the timestamp. The one exception is the reference
(configuration 1): it is the unchanged model, and its scores already existed
from Phases 2 and 3. It covers Phase 4 of the validation rebuild. Nothing here
changes what the live map serves.

## Question

The map is used at census tracts, most of which have no sensor. Does any extra
input, or a different target, make the model better at a place whose nearest
sensors are far away?

## Fixed in advance

| Item | Choice |
|---|---|
| Table | `pipeline/training_table_v4.parquet`, sha256 `{{pipeline/training_table_v4.report.json:v4/sha256}}` |
| Rows | Texas sensors that pass the production screening; days at or below the training cap of {{v4_main.json:meta/pm25_train_cap|.0f}} ug/m3 |
| Model | `{{phase3_model_choice.json:chosen}}`, the model Phase 3 chose (`docs/validation/results/phase3_model_choice.json`), production settings, nothing tuned per configuration |
| Decision protocol | 10 spatial blocks (k-means on sensor coordinates, seed 0). When a block is held out, every sensor within 50 km of it leaves training, and the neighbour inputs of training and test rows ignore every sensor within 50 km of the row's own sensor. Called "the 50 km protocol" below. |
| Also reported | The same with 25 km |
| EPA monitors | Texas reference monitors (AQS hourly data, UTC-day means). They never enter training. The model is trained on sensor rows through 2024 and scored on monitor-days from 2025 on, after one straight line fitted on earlier monitor-days puts its value on the monitors' scale. Three settings: every sensor available, sensors within 25 km of the monitor removed, sensors within 50 km removed. |
| Uncertainty | Paired bootstrap, 1,000 resamples of whole sensors (or whole monitors), 95% percentile interval |
| Code | `python -m pipeline.validation.experiments phase4` |

## Configurations

Twelve, counting the reference and the one that cannot be run. The cap is 12.
Every one is reported, including the ones that fail.

| # | Name | What changes against the reference |
|---|---|---|
| 1 | `reference` | Nothing: the {{phase4_configurations.json:configurations/reference/n_features}} inputs of the production model |
| 2 | `roads` | Adds km of primary and secondary road within 1 km and within 5 km (Census TIGER 2023) |
| 3 | `nei` | Adds point-source PM2.5 emissions within 5 km and within 20 km (EPA NEI 2020) |
| 4 | `elevation` | Adds surface elevation |
| 5 | `impervious` | Adds impervious surface, about a 1 km mean (USGS NLCD 2021) |
| 6 | `population` | Adds population density of the census tract |
| 7 | `all_static` | Adds all of 2 to 6 |
| 8 | `no_latlon` | Removes raw latitude and longitude |
| 9 | `no_latlon_all_static` | Removes raw latitude and longitude and adds all of 2 to 6 |
| 10 | `residual_target` | Same inputs; the model predicts the difference from the 50 km neighbour average, which is added back |
| 11 | `idw_input` | Adds one input: the inverse-distance interpolation of the usable sensors |
| 12 | `satellite` | MAIAC aerosol optical depth at 1 km and TEMPO NO2. **Not run**, see below. |

Every input in 2 to 11 is available to the live server: the static layers are
computed once per tract (`pipeline/static_covariates_tracts.parquet`), and the
interpolation in 11 uses the same live sensor readings as the neighbour averages.

No demographic or EJScreen variable is an input in any configuration. Population
density is a head count per area, not a demographic share. It is tested because
the brief lists it, and it is flagged: even if it passes, it is not adopted
without the authors deciding so, because the equity analysis relates the map to
demographic variables.

## Decision rule

A configuration is **kept** only if both of these hold.

1. **Gain.** On the 50 km protocol, the paired bootstrap 95% interval of
   R2(configuration) minus R2(reference) lies entirely above zero.
2. **No harm at EPA monitors.** The configuration's mean absolute error at the
   monitors is not higher than the reference's, both with every sensor
   available and with sensors within 50 km of the monitor removed. "Not higher"
   is the point estimate. The paired interval is printed next to it, so a
   reader can see whether a failure is inside the noise.

Anything that passes is then re-run on four other block layouts (seeds 1 to 4).
If its gain is not positive on every one of them it is marked fragile and is
not kept.

"Kept" means "worth proposing". It does not put anything on the live map: that
needs the promotion check of Phase 8 and the authors' approval.

## Reported whatever happens

For every configuration: R2, RMSE, MAE, the rank correlation of site means and
the skill above the statewide daily average on the 25 km and 50 km protocols,
each with its paired difference from the reference; in how many of the 10
blocks it has the lower RMSE; and raw and rescaled scores at EPA monitors in
the three settings.

## Limits stated before seeing the results

- Ten comparisons are made and no correction for multiple testing is applied.
  If nothing helps at all, one false pass would still be expected in roughly
  one of every four or five exercises like this one. The monitor guard and the
  other block layouts are the protection.
- `idw_input` was suggested by Phase 2, which found plain interpolation ahead
  of the model beyond 50 km on these same sensors. Its gain on sensors is
  therefore likely to be flattered. The EPA monitors are the independent check.
- The static layers describe 2020 to 2023 and are applied to 2021 onward.
- Sensors are where people chose to put them, mostly in cities. A gain measured
  by holding out sensors says little about rural Texas, where there are almost
  none.
- Road density, impervious surface and population density move together
  (`pipeline/static_covariates.report.json`), so a gain from one of them cannot
  be attributed to that one alone.

## Satellite inputs: not run

Neither satellite input was run. Reading either product needs a NASA Earthdata
login, and the machine this work ran on has none. No copy of the data that
works without a login was found.

What is known about them. The TEMPO delays below were read from NASA's pages
on 20 Dec 2026: they are outside facts, not results of this repo's scripts. The
MAIAC delay was measured by `python -m pipeline.validation.satellite_latency`
from NASA's public catalogue (`docs/validation/results/satellite_latency.json`).

| Input | Record | Delay after the observation | Verdict under the brief's rule |
|---|---|---|---|
| MAIAC aerosol optical depth, 1 km (`MCD19A2`) | 2021 onward is covered | No published figure. From {{satellite_latency.json:period/0}} to {{satellite_latency.json:period/1}}, the Texas tiles ({{satellite_latency.json:granules_used|,d}} files) reached the archive a median of {{satellite_latency.json:hours_after_day_start/median|.0f}} hours after the start of the day they describe, {{satellite_latency.json:hours_after_day_end/median|.0f}} hours after its end; {{satellite_latency.json:hours_after_day_start/share_within_24h|pct0}} arrived within 24 hours of its start. The near-real-time version (`MCD19A2N`) posts one file per tile the following morning and keeps it about a week. | Longer than a day, or next-day at best: **research only**. It could not feed a map that refreshes every 15 minutes. |
| TEMPO NO2 | Starts 2 Aug 2023, so the first two and a half years of the table would be missing | Standard files about 6 hours, near-real-time files about 2 to 3 hours, after each hourly scan. Daylight only, and nothing under cloud. | Under a day, so it is allowed as a live input, but it is absent every night and on cloudy days. |

NASA also reports that the Terra satellite stopped observing on 1 Dec 2026, so
MAIAC now comes from one satellite (Aqua) instead of two.

If they are run later, the same decision rule applies, as configuration 12 and
nothing more: the cap of 12 is already used. Missing values stay missing (cloud,
night, dates before the record starts); nothing is filled. What it takes: an
Earthdata token, a fetcher that samples each product at every sensor and
monitor per UTC day, and about one day of downloads on a laptop.

Sources:
[MAIAC user guide](https://data.lpdaac.earthdatacloud.nasa.gov/lp-prod-public/documents/MCD19_User_Guide_V61.pdf),
[MODIS near-real-time data](https://www.earthdata.nasa.gov/data/instruments/modis/near-real-time-data),
[MODIS status](https://www.earthdata.nasa.gov/data/instruments/modis),
[TEMPO user guide](https://asdc.larc.nasa.gov/documents/tempo/guide/TEMPO_Level-2-3_trace_gas_clouds_user_guide_V2.1.pdf),
[TEMPO near-real-time data](https://www.earthdata.nasa.gov/data/instruments/tempo/near-real-time-data),
[TEMPO data products and delays](https://weather.ndc.nasa.gov/tempo/data-products.html).

## Notes added after the runs (20 Dec 2026)

The sections above are as committed before any configuration ran (commit
08859b6), with two changes, both listed here.

1. **The MAIAC delay.** The version committed before the runs said "a median of
   47 hours", read by hand from catalogue timestamps, not computed by a
   script, and with no stated reference time. The figure in the table above replaces it: a script measured
   every Texas file over a year. The verdict, research only, is unchanged.
2. **The four other block layouts.** The rule says "seeds 1 to 4". K-means
   with 10 random restarts returned exactly the blocks of seed 0 for seeds 2, 3
   and 4, so that re-check would have repeated one layout. The layouts used
   instead are single-start k-means runs, each the first one that puts at least
   10% of sensors in a different block from every earlier layout
   (`block_layout_state` in `pipeline/validation/protocols.py`). The random states used are recorded in
   `docs/validation/results/phase4_configurations.json`. The rule itself (a
   gain on every layout, or the configuration is fragile) is unchanged.
