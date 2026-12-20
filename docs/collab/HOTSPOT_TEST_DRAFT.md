# DRAFT for discussion with Dr. Yunyao Li: a prospective hotspot test in Dallas-Fort Worth

**Status: draft.** Nothing here has been run, bought or deployed. Every number
below is read from `docs/validation/results/hotspot_power.json`, written by
`python -m pipeline.validation.hotspot_power` from data already in this
repository. The design choices are proposals to be changed.

A first version of this draft overstated the instrument noise: it measured
noise around each sensor pair's offset over several years, which keeps slow
drift that the designs below cancel. It said a pair needs a disagreement of
1.57 ug/m3 to be settled; running each design on the sensor record gives
0.84 ug/m3. The first version is kept in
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
   2 weeks, ideally beside an EPA monitor. A unit whose daily readings
   correlate below the group's (the network's well-matched pairs below reach
   a median r of 0.97) is not deployed.
4. **Swap halfway.** Units at the two sites of a pair trade places at the
   midpoint, so each unit's constant offset, and most of a slow drift, cancels
   in the pair's difference. Offsets are not small: between well-matched
   units the median offset is 0.4 ug/m3 and a tenth of pairs are
   offset by 2.6 ug/m3 or more. The median difference measured
   between two DFW sites is 2.2 ug/m3.
5. **Score.** For each pair, the map whose predicted difference is nearer the
   measured difference wins the pair. A two-sided sign test over pairs says
   whether one map wins more often than chance; the paired errors give the size.

## What the noise allows

Close pairs of network sensors play the two sites of a pair: each design is
run on their record, window after window, as it would be run in the field.
They read nearly the same air, so whatever a design reports is its error.

| Pairs | Number | Median distance | Daily SD of the difference | Error of a 12-week test, swap halfway | Error, side by side first |
|---|---|---|---|---|---|
| Every network pair within 0.5 km | 22 | 0.31 km | 4.1 ug/m3 | 0.66 ug/m3 | 1.69 ug/m3 |
| Well-matched pairs (within 1 km, daily r of 0.95 or more) | 14 | 0.80 km | 1.9 ug/m3 | 0.44 ug/m3 | 0.99 ug/m3 |

The errors are root mean squares over every 12-week window of every pair
(169 windows for the well-matched pairs). Swapping halfway is the better
design by far. Side by side first learns the offset in 2 weeks, and day-to-day
differences persist (median lag-one autocorrelation 0.39), so that
offset carries an error a longer test cannot average away: for well-matched
units its error is 1.00 ug/m3 over 1 week and 0.99 over 12, while the swap
falls from 0.69 to 0.44.

**One pair.** With well-matched units and a 5% chance of naming the wrong map,
a 12-week test settles a disagreement between two frozen calls only if they
differ by at least:

| Units per site | Swap halfway | Side by side first, no swap |
|---|---|---|
| 1 | 1.45 ug/m3 | 3.24 ug/m3 |
| 2 | 1.02 ug/m3 | 2.29 ug/m3 |
| 3 | 0.84 ug/m3 | 1.87 ug/m3 |

With unscreened network units the figure for 3 units per site and a swap is
1.25 ug/m3: screening the units matters. Dividing by the square root of
the number of units assumes their errors are independent; units of one batch
may share errors, in which case extra units help less than this.

**Many pairs.** If the better map is nearer the measurement in 70%, 80% or 90% of
pairs, a sign test needs 54, 23 or 12 pairs for 80% power. These are the
smallest numbers from which every larger number keeps that power: an exact
test's power saws up and down, and 49, 20 and 12 pairs first reach it but can
lose it when a pair is added. The win rate depends on how far apart the frozen
calls are, compared with the noise.

## What this says about the maps we have now

Holding DFW out of training (62 sensors, 231 pairs 2 to 20 km apart), the measured
difference between two sites has a median size of 2.2 ug/m3. Over 12-week
windows, the length of the test (1,353 windows of 229 pairs), the model and
kriging disagree about those differences by a median of 0.22 ug/m3; a tenth of
windows disagree by 0.73 or more, and the largest by 1.96.
91 windows (6.7%), in 46 of the pairs, reach the 0.84 ug/m3 that one pair
can settle with 3 well-matched units per site and a swap. So some pairs
where these two maps disagree could each be settled, if they were found in
advance. As a sign test, telling the two maps apart would take
12 pairs chosen at the top tenth of their disagreement (12 weeks, 3 units per
site, a swap) and 77 at a typical one, and both counts assume that one of the
two maps is exactly right.

These disagreements come from a model that never saw DFW, at sites that
already have a sensor. The live model is trained with DFW and the real sites
would have no sensor; whether that makes the maps disagree more was not
measured with sensor pairs. At the 4 pairs of DFW EPA monitors 2 to 20 km
apart, with a model trained on DFW and no sensor within 5 km of either
monitor, the 12-week disagreement has a median of 0.21 ug/m3 and a
largest value of 0.58: too few pairs to say more.

Both sensor-based maps smooth across a city; neither can see a source the
sensors cannot see. **The test is worth running against a map that can**: CMAQ
at 200 m resolves roads and plants. The deciding input is CMAQ's own call: how
many DFW site pairs does CMAQ put 0.84 ug/m3 or more apart where the sensor
maps do not?

A caution on the sensor pairs used here: in a held-out city with live
neighbours, each sensor of a pair is a neighbour of the other, so a reading
that is high at one site pulls the prediction up at the other. The predicted
differences then run against the measured ones (correlation -0.77 for the model). They
size the disagreement between maps but cannot score it.

EPA monitors never feed the maps, so pairs of monitors can score them, with
one caution: the PurpleAirs beside a monitor do feed the maps there
(29 of the 62 Texas monitors have one within 5 km). Over the four largest
cities from 2025 on, intervals resampling whole monitors:

| Monitor pairs | Pairs | Model calls the dirtier monitor right | Kriging |
|---|---|---|---|
| Any distance (median 36 km), every sensor | 117 | 68% (47% to 82%) | 64% (49% to 78%) |
| 2 to 20 km, every sensor | 31 | 58% (21% to 89%) | 65% (34% to 100%) |
| 2 to 20 km, no sensor within 5 km | 31 | 55% (23% to 88%) | 39% (14% to 72%) |

Pairs at any distance mostly measure regional contrasts, not the nearby-site
contrasts this test is about. At 2 to 20 km every interval is wide and they
overlap: these pairs cannot rank the maps. In DFW alone there are
4 monitor pairs 2 to 20 km apart.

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
