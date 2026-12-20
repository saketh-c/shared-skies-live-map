"""Numbers for the prospective hotspot test (docs/collab/HOTSPOT_TEST_DRAFT.md).

The test: pick pairs of nearby DFW sites where two mapping methods disagree
about which is dirtier, freeze both methods' predictions, then measure both
sites with calibrated sensors. This script measures, from data already in the
repository, the three things that design needs:

  A  sensor-to-sensor noise: two PurpleAir sensors standing almost together
     play the two sites of a pair, and each test design is run on their
     record, window by window, exactly as it would be run in the field: the
     error of the design is what it reports as the difference between two
     places with the same air;
  B  what there is to detect in DFW: how far apart nearby sites really are,
     and how much the model and plain kriging disagree about them over a
     window as long as the test, when DFW is held out of training;
  D  the same pair question asked of EPA reference monitors inside each
     city: instruments that are calibrated and never feed the map. Their
     nearby PurpleAirs do, so it is asked with every sensor and again with the
     sensors within MONITOR_BUFFER_KM of each monitor removed;
  C  the power calculation: how large a disagreement between two frozen
     predictions a W-week measurement can settle for one pair, how many DFW
     pair-windows disagree by that much, and how many pairs a sign test needs
     to tell which method is right more often.

The first version of this script measured the noise as the spread of W-week
means around each pair's whole-record offset. That keeps slow drift that a
swap or a fresh co-location cancels, and it overstated the noise of both
designs (results/superseded/hotspot_power_whole_record_offset.json).

Noise is given for two sets of pairs, because the network's own close pairs
are not all good instruments: every pair within COLOCATED_KM ("the network as
it is"), and the pairs within MATCHED_KM whose daily readings correlate at
MATCHED_R or better ("well-matched units", what a co-location check before the
test would select).

    python -m pipeline.validation.hotspot_power --model rf80

Everything is written to docs/validation/results/hotspot_power.json.
"""
from __future__ import annotations

import argparse
import sys

import numpy as np
import pandas as pd
from scipy import stats

from . import analysis, config as C, datasets, monitors, protocols, provenance, run
from .data import haversine_km

CLOSE_BINS_KM = ((0.0, 0.25), (0.25, 0.5), (0.5, 1.0), (1.0, 2.0))
COLOCATED_KM = 0.5            # pairs this close stand in for "side by side" (an upper bound on unit noise)
MATCHED_KM, MATCHED_R = 1.0, 0.95   # "well-matched units": close pairs that track each other this well
SENSORS_PER_SITE = (1, 2, 3)
MIN_COMMON_DAYS = 180
WEEKS = (1, 2, 3, 4, 6, 8, 12)
BLOCK_COVERAGE = 0.7          # a W-week block counts if this share of its days has both sensors
PAIR_KM = (2.0, 20.0)         # "nearby but distinct" sites for the DFW test
MIN_PAIR_DAYS = 100
CITY = "DFW"
PROTO = "city_DFW_live"
ALPHA, POWER = 0.05, 0.80
WIN_RATES = (0.7, 0.8, 0.9)
COLOCATION_WEEKS = 2          # side-by-side weeks before deployment, used to remove the offset
TEST_WEEKS = 12               # the test length the draft proposes
MONITOR_BUFFER_KM = 5.0       # D asked again with no PurpleAir this close to either monitor: farther
                              # than the nearest sensor is from a typical census tract
Z_ONE_SIDED = float(stats.norm.ppf(1 - ALPHA))


# ── A: noise between sensors that stand almost together ──────────────────────
def _pair_series(P, i, j):
    """Daily difference of two sensors on the days both report."""
    both = np.isfinite(P[:, i]) & np.isfinite(P[:, j])
    return both, P[both, i] - P[both, j]


class _Segments:
    """Means of a daily series over stretches of calendar days, from
    cumulative sums; a stretch counts only if BLOCK_COVERAGE of its days
    are present."""

    def __init__(self, day_number, values, n_days):
        v, c = np.zeros(n_days), np.zeros(n_days)
        v[day_number], c[day_number] = values, 1.0
        self.cv, self.cc, self.n = np.r_[0.0, np.cumsum(v)], np.r_[0.0, np.cumsum(c)], n_days

    def mean(self, start, length):
        end = start + length
        if end > self.n:
            return np.nan
        k = self.cc[end] - self.cc[start]
        return (self.cv[end] - self.cv[start]) / k if k >= BLOCK_COVERAGE * length else np.nan


def design_errors(day_number, d, n_days, weeks, colocation_weeks=COLOCATION_WEEKS):
    """Run both designs on one pair of units that stand together, window after
    window. d is their raw daily difference: each design must remove the
    units' offset itself, so nothing is subtracted beforehand.

      crossover       a window of 7W days; the units swap sites at its midpoint;
                      the design reports (mean of the first half minus mean of
                      the second half) / 2
      colocate_first  a window of 7(C + W) days; side by side for the first 7C
                      days, which gives the offset; the design reports the mean
                      over the next 7W days minus that offset

    The two units read the same air, so whatever a design reports is its error
    (for units a few hundred metres apart, real air differences that change
    over time are counted as error too: an upper bound)."""
    seg = _Segments(day_number, d, n_days)
    n, c = 7 * weeks, 7 * colocation_weeks
    h = n // 2
    cross = [(seg.mean(s, h) - seg.mean(s + h, n - h)) / 2.0 for s in range(0, n_days - n + 1, n)]
    first = [seg.mean(s + c, n) - seg.mean(s, c) for s in range(0, n_days - n - c + 1, n + c)]
    return {"crossover": np.asarray([e for e in cross if np.isfinite(e)]),
            "colocate_first": np.asarray([e for e in first if np.isfinite(e)])}


def close_pairs(ds, max_pm=C.PM25_TRAIN_CAP, max_km=2.0):
    """One record per pair of screened sensors within max_km with enough
    common days: distance, correlation, offset, daily noise and the W-week
    block means of the offset-removed difference."""
    P = np.where(ds.M > 0, ds.Y, np.nan)          # T x S, screened sensors only
    if max_pm is not None:
        P = np.where(P <= max_pm, P, np.nan)
    days = np.asarray((ds.days - ds.days[0]).days)          # calendar day numbers
    n_days = int(days.max()) + 1
    ii, jj = np.where(np.triu((ds.DK >= 0) & (ds.DK <= max_km), 1))
    out = []
    for i, j in zip(ii, jj):
        both, d = _pair_series(P, i, j)
        if both.sum() < MIN_COMMON_DAYS:
            continue
        a, b = P[both, i], P[both, j]
        off = d.mean()
        r = d - off
        lag = np.diff(days[both]) == 1
        ac = float(np.corrcoef(r[:-1][lag], r[1:][lag])[0, 1]) if lag.sum() > 30 else np.nan
        slope, icpt = np.polyfit(b, a, 1)
        out.append({"km": float(ds.DK[i, j]), "days": int(both.sum()), "offset": float(off),
                    "corr": float(np.corrcoef(a, b)[0, 1]),
                    "sd_daily": float(r.std(ddof=1)), "lag1": ac,
                    "sd_daily_after_line": float((a - (icpt + slope * b)).std(ddof=1)),
                    "mean_level": float((a.mean() + b.mean()) / 2),
                    "designs": {w: design_errors(days[both], d, n_days, w) for w in WEEKS}})
    return out


def describe_pairs(pairs):
    """Summary of a set of pair records, with each design's error per window
    length: the root mean square over every window of every pair (around
    zero, so a drift that a design fails to cancel counts against it)."""
    if not pairs:
        return {"pairs": 0}
    t = pd.DataFrame([{k: v for k, v in p.items() if k != "designs"} for p in pairs])
    des = {}
    for name in ("crossover", "colocate_first"):
        des[name] = {}
        for w in WEEKS:
            e = [p["designs"][w][name] for p in pairs if len(p["designs"][w][name])]
            if not e:
                continue
            allw = np.concatenate(e)
            des[name][str(w)] = {"rms_error": float(np.sqrt(np.mean(allw ** 2))),
                                 "abs_error_p90": float(np.percentile(np.abs(allw), 90)),
                                 "mean_error": float(allw.mean()),
                                 "windows": int(len(allw)), "pairs": int(len(e))}
    return {"pairs": int(len(t)),
            "median_km": float(t["km"].median()),
            "median_common_days": float(t["days"].median()),
            "correlation_of_daily_readings_median": float(t["corr"].median()),
            "sd_daily_difference_median": float(t["sd_daily"].median()),
            "sd_daily_difference_pooled": float(np.sqrt((t["sd_daily"] ** 2 * (t["days"] - 1)).sum()
                                                        / (t["days"] - 1).sum())),
            "sd_daily_after_a_fitted_line_median": float(t["sd_daily_after_line"].median()),
            "lag1_autocorrelation_median": float(t["lag1"].median()),
            "offset_between_units_sd": float(t["offset"].std(ddof=1)) if len(t) > 2 else None,
            "offset_between_units_median_abs": float(t["offset"].abs().median()),
            "offset_between_units_p90_abs": float(t["offset"].abs().quantile(0.9)),
            "mean_level_median": float(t["mean_level"].median()),
            "design_error": des}


def design_rms(summary, design):
    return {int(w): v["rms_error"] for w, v in summary.get("design_error", {}).get(design, {}).items()}


# ── B: what there is to detect in DFW ────────────────────────────────────────
def dfw_pairs(ds, model, seed=0):
    preds = {}
    for name in (model, "baseline:kriging", "baseline:idw"):
        p = run.load_pred(ds, PROTO, name, seed)
        if p is None:
            run.run_protocol(ds, PROTO, [model], monitors=None, with_kriging=True, n_boot=0, seed=seed,
                             verbose=False, reference=model)
            p = run.load_pred(ds, PROTO, name, seed)
        preds[name] = p
    city = protocols.city_sensors(ds, CITY)
    idx = np.where(city)[0]
    # T x S arrays of observation and each method's held-out value on scored rows
    ok = np.isfinite(preds[model]) & np.isfinite(preds["baseline:kriging"])
    A = {k: np.full((ds.T, ds.S), np.nan) for k in ("obs", "model", "kriging", "idw")}
    A["obs"][ds.di[ok], ds.si[ok]] = ds.y[ok]
    A["model"][ds.di[ok], ds.si[ok]] = preds[model][ok]
    A["kriging"][ds.di[ok], ds.si[ok]] = preds["baseline:kriging"][ok]
    A["idw"][ds.di[ok], ds.si[ok]] = preds["baseline:idw"][ok]
    days = np.asarray((ds.days - ds.days[0]).days)
    rows, windows = [], {w: [] for w in WEEKS}
    for x in range(len(idx)):
        for y in range(x + 1, len(idx)):
            i, j = idx[x], idx[y]
            km = ds.DK[i, j]
            if not (PAIR_KM[0] <= km <= PAIR_KM[1]):
                continue
            both = np.isfinite(A["obs"][:, i]) & np.isfinite(A["obs"][:, j])
            if both.sum() < MIN_PAIR_DAYS:
                continue
            rows.append({"km": float(km), "days": int(both.sum()),
                         **{k: float((A[k][both, i] - A[k][both, j]).mean()) for k in A}})
            gap = (A["model"][both, i] - A["model"][both, j]) - (A["kriging"][both, i] - A["kriging"][both, j])
            for w in WEEKS:
                windows[w] += [(len(rows) - 1, abs(v)) for v in window_means(days[both], gap, w)]
    return pd.DataFrame(rows), int(len(idx)), {w: np.asarray(v).reshape(-1, 2) for w, v in windows.items()}


def window_means(day_number, values, weeks):
    """Means over consecutive windows of 7W calendar days (from the first day
    of the record), each with BLOCK_COVERAGE of its days present."""
    n_days = int(day_number.max()) + 1 if len(day_number) else 0
    seg, n = _Segments(day_number, values, n_days), 7 * weeks
    out = [seg.mean(s, n) for s in range(0, n_days - n + 1, n)]
    return [v for v in out if np.isfinite(v)]


def window_summary(win, threshold=None):
    """win: rows of (pair number, |disagreement| over one window)."""
    if not len(win):
        return {"windows": 0}
    v = win[:, 1]
    out = {"windows": int(len(v)), "pairs": int(len(np.unique(win[:, 0]))),
           **_q(v, (0.5, 0.75, 0.9)), "max": float(v.max())}
    if threshold is not None:
        hit = v >= threshold
        out.update({"windows_at_or_above": int(hit.sum()), "share_of_windows": float(hit.mean()),
                    "pairs_with_a_window_at_or_above": int(len(np.unique(win[hit, 0])))})
    return out


def _q(v, qs=(0.25, 0.5, 0.75)):
    v = np.asarray(v, float)
    return {"p%d" % round(100 * q): float(np.quantile(v, q)) for q in qs}


def summarize_pairs(t, unit_offset_sd):
    out = {"pairs": int(len(t)), "median_km": float(t["km"].median()), "median_common_days": float(t["days"].median()),
           "abs_observed_difference": _q(t["obs"].abs()),
           "abs_difference_the_model_predicts": _q(t["model"].abs()),
           "abs_difference_kriging_predicts": _q(t["kriging"].abs()),
           "abs_disagreement_model_vs_kriging": _q((t["model"] - t["kriging"]).abs(), (0.25, 0.5, 0.75, 0.9)),
           "share_of_pairs_where_methods_disagree_on_the_sign": float((np.sign(t["model"]) != np.sign(t["kriging"])).mean())}
    for k in ("model", "kriging", "idw"):
        out["correlation_of_%s_difference_with_observed" % k] = float(np.corrcoef(t[k], t["obs"])[0, 1])
        out["share_of_pairs_with_the_sign_right_%s" % k] = float((np.sign(t[k]) == np.sign(t["obs"])).mean())
    closer = (t["model"] - t["obs"]).abs() < (t["kriging"] - t["obs"]).abs()
    out["share_of_pairs_where_the_model_is_closer_than_kriging"] = float(closer.mean())
    # pairs whose observed difference is larger than twice the unit-to-unit offset: differences that
    # are unlikely to be two uncalibrated sensors disagreeing about the same air
    if unit_offset_sd:
        big = t["obs"].abs() > 2 * unit_offset_sd
        out["pairs_with_observed_difference_above_twice_the_unit_offset_sd"] = int(big.sum())
        if big.sum() >= 5:
            for k in ("model", "kriging"):
                out["share_with_the_sign_right_among_those_%s" % k] = float(
                    (np.sign(t.loc[big, k]) == np.sign(t.loc[big, "obs"])).mean())
    return out


# ── D: EPA monitor pairs inside each city ────────────────────────────────────
def monitor_pairs(ds, frame, model, buffers=(0.0, MONITOR_BUFFER_KM)):
    """Pairs of Texas EPA monitors inside one city. The model is trained on
    sensors through TRAIN_LAST_YEAR (DFW included, like the live map); only
    later monitor-days count. A monitor never enters the model's inputs, but
    the PurpleAirs beside it do: with buffer b, every sensor within b km of a
    monitor is removed from its inputs (and, as everywhere in the harness,
    from the training rows' neighbour inputs). Each is reported for pairs at
    any distance and for pairs PAIR_KM apart, the distances the test is for."""
    mon = monitors.Monitors(ds, frame, pool="all")
    days = np.asarray((ds.days - ds.days[0]).days)
    out = {}
    for b in buffers:
        est, nb, _ = monitors.predict(ds, mon, model, b)
        refs = mon.references(ds, b, nb, with_kriging=True, train_through=C.TRAIN_LAST_YEAR)
        vals = {"obs": mon.y, "model": est, "kriging": refs["kriging"], "idw": refs["idw"]}
        test = (mon.year > C.TRAIN_LAST_YEAR) & np.isfinite(est) & np.isfinite(refs["kriging"])
        A = {k: np.full((ds.T, mon.Q), np.nan) for k in vals}
        for k, v in vals.items():
            A[k][mon.r[test], mon.q[test]] = v[test]
        res, everything = {}, []
        for city, (lat, lon, rad) in C.CITIES.items():
            sites = np.where(mon.tx & (haversine_km(mon.lat, mon.lon, lat, lon) <= rad))[0]
            rows, win = [], []
            for x in range(len(sites)):
                for y in range(x + 1, len(sites)):
                    i, j = sites[x], sites[y]
                    both = np.isfinite(A["obs"][:, i]) & np.isfinite(A["obs"][:, j])
                    if both.sum() < MIN_PAIR_DAYS:
                        continue
                    rows.append({"city": city, "a": int(i), "b": int(j), "km": float(mon.Dmm[i, j]),
                                 "days": int(both.sum()),
                                 **{k: float((A[k][both, i] - A[k][both, j]).mean()) for k in A}})
                    if PAIR_KM[0] <= mon.Dmm[i, j] <= PAIR_KM[1]:
                        gap = ((A["model"][both, i] - A["model"][both, j])
                               - (A["kriging"][both, i] - A["kriging"][both, j]))
                        win += [(len(rows) - 1, abs(v)) for v in window_means(days[both], gap, TEST_WEEKS)]
            t = pd.DataFrame(rows)
            everything.append(t)
            near = t[(t["km"] >= PAIR_KM[0]) & (t["km"] <= PAIR_KM[1])] if len(t) else t
            res[city] = {"monitors": int(len(sites)), "any_distance": _pair_agreement(t),
                         "pairs_2_to_20_km": _pair_agreement(near),
                         "disagreement_model_vs_kriging_%d_week_windows_2_to_20_km" % TEST_WEEKS:
                             window_summary(np.asarray(win).reshape(-1, 2))}
        t = pd.concat(everything, ignore_index=True)
        res["all_four_cities"] = {"any_distance": _pair_agreement(t),
                                  "pairs_2_to_20_km": _pair_agreement(t[(t["km"] >= PAIR_KM[0]) & (t["km"] <= PAIR_KM[1])])}
        nearest = np.where(mon.pool[None, :], mon.D, np.inf).min(1)
        res["texas_monitors"] = int(mon.tx.sum())
        res["texas_monitors_with_a_sensor_within_%g_km" % MONITOR_BUFFER_KM] = int((nearest[mon.tx] <= MONITOR_BUFFER_KM).sum())
        out["buffer_%g_km" % b] = res
    return out


def _weighted_agreement(t, w, k):
    """Share of pairs with the sign right and the correlation of predicted
    with observed differences, each pair counted w times."""
    right = (np.sign(t[k].to_numpy()) == np.sign(t["obs"].to_numpy())).astype(float)
    share = float((w * right).sum() / w.sum())
    x, y = t[k].to_numpy(), t["obs"].to_numpy()
    mx, my = (w * x).sum() / w.sum(), (w * y).sum() / w.sum()
    sx, sy = np.sqrt((w * (x - mx) ** 2).sum()), np.sqrt((w * (y - my) ** 2).sum())
    r = float((w * (x - mx) * (y - my)).sum() / (sx * sy)) if sx > 0 and sy > 0 else np.nan
    return share, r


def _pair_agreement(t, n_boot=C.N_BOOT, seed=0):
    """Pairs share monitors, so they are not independent: the intervals
    resample whole monitors (a pair drawn a x b times counts a x b times)."""
    if len(t) < 3:
        return {"pairs": int(len(t))}
    out = {"pairs": int(len(t)), "monitors_in_pairs": int(len(set(t["a"]) | set(t["b"]))),
           "median_km": float(t["km"].median()), "abs_observed_difference": _q(t["obs"].abs())}
    sites = np.array(sorted(set(t["a"]) | set(t["b"])))
    pos = {s_: n for n, s_ in enumerate(sites)}
    ia, ib = t["a"].map(pos).to_numpy(), t["b"].map(pos).to_numpy()
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, len(sites), size=(n_boot, len(sites)))
    one = np.ones(len(t))
    for k in ("model", "kriging", "idw"):
        share, r = _weighted_agreement(t, one, k)
        bs, br = [], []
        for d in draws:
            cnt = np.bincount(d, minlength=len(sites)).astype(float)
            w = cnt[ia] * cnt[ib]
            if (w > 0).sum() < 3:
                continue
            a_, b_ = _weighted_agreement(t, w, k)
            bs.append(a_)
            br.append(b_)
        br = np.asarray(br)[np.isfinite(br)]
        out["abs_difference_%s_predicts_median" % k] = float(t[k].abs().median())
        out["share_of_pairs_with_the_sign_right_%s" % k] = share
        out["share_of_pairs_with_the_sign_right_%s_ci95" % k] = [float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))]
        out["correlation_of_%s_difference_with_observed" % k] = r
        out["correlation_of_%s_difference_with_observed_ci95" % k] = [float(np.percentile(br, 2.5)), float(np.percentile(br, 97.5))]
    return out


# ── C: power ─────────────────────────────────────────────────────────────────
def detectable(summary, windows):
    """For each test length W and number of units per site, the smallest
    disagreement between two frozen predictions that one pair can settle: the
    midpoint between the predictions must lie at least Z_ONE_SIDED standard
    errors from the truth (a 5% chance of naming the wrong method when one of
    them is right). The standard error is the design's own error over W weeks
    (design_errors), divided by sqrt(k) for k units per site, which assumes
    the units' errors are independent.

    `windows` are the DFW pairs' |model - kriging| over W-week windows, the
    time scale of the test; how many reach the detectable size is reported."""
    out = {}
    for w in WEEKS:
        row = {}
        for k in SENSORS_PER_SITE:
            cell = {}
            for design in ("crossover", "colocate_first"):
                rms = design_rms(summary, design).get(w)
                if rms is None:
                    continue
                se = rms / np.sqrt(k)
                cell[design] = {"standard_error": float(se), "smallest_disagreement": float(2 * Z_ONE_SIDED * se),
                                "dfw": window_summary(windows.get(w, np.zeros((0, 2))), 2 * Z_ONE_SIDED * se)}
            if cell:
                row[str(k)] = cell
        if row:
            out[str(w)] = row
    return out


def noisy_sign_test(rms_by_week, sizes, weeks=TEST_WEEKS, sensors_per_site=3):
    """When one pair cannot be settled, many pairs still can: if one method is
    exactly right and the other is off by `size`, the measurement lands nearer
    the right one with probability Phi(size / (2 SE)). This gives that
    probability and the pairs a sign test then needs, for a crossover test of
    `weeks` weeks with `sensors_per_site` units per site."""
    if weeks not in rms_by_week:
        return None
    se = rms_by_week[weeks] / np.sqrt(sensors_per_site)
    out = {"weeks": weeks, "sensors_per_site": sensors_per_site, "design": "crossover",
           "standard_error": float(se), "by_size_of_disagreement": {}}
    for label, size in sizes.items():
        pw = float(stats.norm.cdf(size / (2.0 * se)))
        out["by_size_of_disagreement"][label] = dict({"disagreement_ug_m3": float(size),
                                                      "chance_the_right_method_is_nearer": pw},
                                                     **pairs_needed(pw, n_max=5000))
    return out


def sign_test_power(n, p, alpha=ALPHA):
    """Power of the exact two-sided sign test on n pairs when one method is
    truly closer in a share p of them, and the wins that reject."""
    # two-sided rejection region: k <= lo or k >= hi, each tail at most alpha / 2
    hi = int(stats.binom.isf(alpha / 2, n, 0.5)) + 1
    lo = n - hi
    return float(stats.binom.sf(hi - 1, n, p) + stats.binom.cdf(lo, n, p)), hi


def pairs_needed(p, alpha=ALPHA, power=POWER, n_max=400):
    """Number of pairs for an exact two-sided sign test to reject "each method
    is closer half the time" with the given power, when one method is truly
    closer in a share p of pairs. Power of an exact test saws up and down
    with n, so "pairs" is the smallest n from which every larger n (up to
    n_max) keeps the power; "first_n_with_the_power" is where it is first
    reached, possibly to be lost again by adding a pair."""
    pw = [sign_test_power(n, p, alpha) for n in range(5, n_max + 1)]
    ok = np.array([v >= power for v, _ in pw])
    if not ok.any():
        return {"pairs": None}
    first = int(np.argmax(ok))
    bad = np.where(~ok)[0]
    stable = int(bad.max()) + 1 if len(bad) and bad.max() > first else first
    if stable >= len(ok):
        return {"pairs": None, "first_n_with_the_power": first + 5}
    return {"pairs": stable + 5, "power": pw[stable][0], "reject_if_wins_at_least": pw[stable][1],
            "first_n_with_the_power": first + 5}


def build(model="rf80", seed=0):
    ds, frame = datasets.get_with_frame("v4")
    pairs = close_pairs(ds)
    pairs_all = close_pairs(ds, max_pm=None)
    bins = []
    for lo, hi in CLOSE_BINS_KM:
        sel = [p for p in pairs if (p["km"] > lo or lo == 0) and p["km"] <= hi]
        bins.append(dict({"km_from": lo, "km_to": hi}, **describe_pairs(sel)))
    as_is = describe_pairs([p for p in pairs if p["km"] <= COLOCATED_KM])
    as_is_all = describe_pairs([p for p in pairs_all if p["km"] <= COLOCATED_KM])
    matched = describe_pairs([p for p in pairs if p["km"] <= MATCHED_KM and p["corr"] >= MATCHED_R])
    dfw, n_city, windows = dfw_pairs(ds, model, seed)
    summ = summarize_pairs(dfw, as_is.get("offset_between_units_sd"))
    dis = (dfw["model"] - dfw["kriging"]).abs().to_numpy()
    summ["largest_disagreement_model_vs_kriging"] = float(dis.max()) if len(dis) else None
    summ["disagreement_model_vs_kriging_by_window"] = {str(w): window_summary(windows[w]) for w in WEEKS}
    test_win = summ["disagreement_model_vs_kriging_by_window"][str(TEST_WEEKS)]
    out = {"written_by": "python -m pipeline.validation.hotspot_power", **provenance.stamp(),
           "dataset": "v4", "model": model, "seed": seed,
           "readings_used_for_noise": "days at or below %g ug/m3 for both sensors" % C.PM25_TRAIN_CAP,
           "A_noise_between_close_sensors": {
               "definition": "pairs of screened sensors with at least %d common days; each design is run on the "
                             "pair's raw daily difference over consecutive windows (crossover: 7 x W days, "
                             "swapped at the midpoint; colocate_first: %d weeks side by side then W weeks), each "
                             "stretch with at least %d%% of its days present; design_error is the root mean "
                             "square of what the design reports, over every window of every pair"
                             % (MIN_COMMON_DAYS, COLOCATION_WEEKS, round(100 * BLOCK_COVERAGE)),
               "by_distance": bins,
               "network_as_it_is": dict(as_is, what="every pair within %g km" % COLOCATED_KM),
               "network_as_it_is_with_every_reading": dict(as_is_all, what="the same pairs, days above the cap included"),
               "well_matched_units": dict(matched, what="pairs within %g km whose daily readings correlate at %g or "
                                                        "better" % (MATCHED_KM, MATCHED_R))},
           "B_dfw_pairs": {
               "definition": "pairs of %s sensors %g to %g km apart with at least %d common scored days; "
                             "predictions are held out (%s: DFW never seen in training, its sensors live "
                             "as neighbours); disagreement_model_vs_kriging_by_window is |model - kriging| "
                             "for the pair's difference, averaged over W-week windows, the test's time scale"
                             % (CITY, PAIR_KM[0], PAIR_KM[1], MIN_PAIR_DAYS, PROTO),
               "dfw_sensors": n_city, **summ},
           "D_epa_monitor_pairs": {
               "definition": "pairs of Texas EPA monitors inside one city with at least %d common days after %d; "
                             "the model is trained on sensors through %d; buffer_0_km: every sensor is available "
                             "as a neighbour; buffer_%g_km: sensors within %g km of a monitor are not"
                             % (MIN_PAIR_DAYS, C.TRAIN_LAST_YEAR, C.TRAIN_LAST_YEAR, MONITOR_BUFFER_KM, MONITOR_BUFFER_KM),
               **monitor_pairs(ds, frame, model)},
           "C_power": {
               "alpha": ALPHA, "power": POWER, "colocation_weeks": COLOCATION_WEEKS, "test_weeks": TEST_WEEKS,
               "rule_for_one_pair": "the midpoint between the two frozen predictions lies at least %.3f standard "
                                    "errors from the truth" % Z_ONE_SIDED,
               "smallest_disagreement_one_pair_can_settle": {
                   "well_matched_units": detectable(matched, windows),
                   "network_as_it_is": detectable(as_is, windows)},
               "pairs_for_a_sign_test": {("%g" % p): pairs_needed(p) for p in WIN_RATES},
               "sign_test_when_single_pairs_stay_noisy": {
                   "well_matched_units": noisy_sign_test(design_rms(matched, "crossover"), {
                       "p50": test_win["p50"], "p90": test_win["p90"], "largest": test_win["max"]})}}}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m pipeline.validation.hotspot_power", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="rf80")
    a = ap.parse_args(argv)
    out = build(a.model)
    p = analysis.write_json(out, "hotspot_power.json")
    A, B, Cp = out["A_noise_between_close_sensors"], out["B_dfw_pairs"], out["C_power"]
    for name in ("network_as_it_is", "well_matched_units"):
        b = A[name]
        if b.get("pairs"):
            print("  %-18s %3d pairs, daily r %.3f, daily SD %.2f, design RMS error by weeks %s" % (
                name, b["pairs"], b["correlation_of_daily_readings_median"], b["sd_daily_difference_median"],
                {d: {w: round(v["rms_error"], 2) for w, v in t.items()} for d, t in b["design_error"].items()}))
    print("  DFW pairs:", B["pairs"], "whole-record disagreement", {k: round(v, 2) for k, v in
                                                                    B["abs_disagreement_model_vs_kriging"].items()},
          "| %d-week windows" % TEST_WEEKS,
          {k: (round(v, 2) if isinstance(v, float) else v)
           for k, v in B["disagreement_model_vs_kriging_by_window"][str(TEST_WEEKS)].items()})
    for buf, res in out["D_epa_monitor_pairs"].items():
        if not buf.startswith("buffer_"):
            continue
        for city, v in res.items():
            if not isinstance(v, dict):
                continue
            for dist in ("any_distance", "pairs_2_to_20_km"):
                a = v.get(dist, {})
                if a.get("pairs", 0) >= 3:
                    print("  EPA %-12s %-16s %-16s %3d pairs: sign right model %.2f kriging %.2f idw %.2f" % (
                        buf, city, dist, a["pairs"], a["share_of_pairs_with_the_sign_right_model"],
                        a["share_of_pairs_with_the_sign_right_kriging"], a["share_of_pairs_with_the_sign_right_idw"]))
    for name, tab in Cp["smallest_disagreement_one_pair_can_settle"].items():
        for w in ("4", "12"):
            if w in tab:
                print("  %-18s %2s weeks: %s" % (name, w, {k: {d: (round(v[d]["smallest_disagreement"], 2),
                                                                    v[d]["dfw"].get("pairs_with_a_window_at_or_above"))
                                                                for d in v} for k, v in tab[w].items()}))
    print("  pairs for a sign test:", {k: v["pairs"] for k, v in Cp["pairs_for_a_sign_test"].items()})
    print("wrote", p)


if __name__ == "__main__":
    sys.exit(main())
