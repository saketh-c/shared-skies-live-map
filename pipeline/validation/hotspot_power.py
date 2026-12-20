"""Numbers for the prospective hotspot test (docs/collab/HOTSPOT_TEST_DRAFT.md).

The test: pick pairs of nearby DFW sites where two mapping methods disagree
about which is dirtier, freeze both methods' predictions, then measure both
sites with calibrated sensors. This script measures, from data already in the
repository, the three things that design needs:

  A  sensor-to-sensor noise: how much the difference between two PurpleAir
     sensors standing almost together wanders, per day and per W-week mean,
     once their constant offset is removed (a co-location removes it);
  B  what there is to detect in DFW: how far apart nearby sites really are,
     and how much the model and plain kriging disagree about them when DFW is
     held out of training;
  D  the same pair question asked of EPA reference monitors inside each
     city: instruments that are calibrated, and that never feed the map, so
     the leave-one-out artefact of B does not apply;
  C  the power calculation: how large a disagreement between two frozen
     predictions a W-week measurement can settle for one pair, how many DFW
     pairs disagree by that much, and how many pairs a sign test needs to
     tell which method is right more often.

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
Z_ONE_SIDED = float(stats.norm.ppf(1 - ALPHA))


# ── A: noise between sensors that stand almost together ──────────────────────
def _pair_series(P, i, j):
    """Daily difference of two sensors on the days both report."""
    both = np.isfinite(P[:, i]) & np.isfinite(P[:, j])
    return both, P[both, i] - P[both, j]


def _block_means(day_number, d, weeks):
    """Means of d over consecutive blocks of 7 * weeks calendar days."""
    size = 7 * weeks
    blk = day_number // size
    out = []
    for b in np.unique(blk):
        m = blk == b
        if m.sum() >= BLOCK_COVERAGE * size:
            out.append(d[m].mean())
    return np.asarray(out)


def _pooled_sd(groups):
    """SD of block means around their own pair's mean, pooled over pairs with
    the usual degrees of freedom (a pair with k blocks contributes k - 1)."""
    ss = sum(float(((g - g.mean()) ** 2).sum()) for g in groups)
    dof = sum(len(g) - 1 for g in groups)
    return (float(np.sqrt(ss / dof)), int(dof)) if dof > 0 else (None, 0)


def close_pairs(ds, max_pm=C.PM25_TRAIN_CAP, max_km=2.0):
    """One record per pair of screened sensors within max_km with enough
    common days: distance, correlation, offset, daily noise and the W-week
    block means of the offset-removed difference."""
    P = np.where(ds.M > 0, ds.Y, np.nan)          # T x S, screened sensors only
    if max_pm is not None:
        P = np.where(P <= max_pm, P, np.nan)
    days = np.asarray((ds.days - ds.days[0]).days)          # calendar day numbers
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
                    "blocks": {w: _block_means(days[both], r, w) for w in WEEKS}})
    return out


def describe_pairs(pairs):
    """Summary of a set of pair records, with the pooled W-week noise."""
    if not pairs:
        return {"pairs": 0}
    t = pd.DataFrame([{k: v for k, v in p.items() if k != "blocks"} for p in pairs])
    blk = {}
    for w in WEEKS:
        groups = [p["blocks"][w] for p in pairs if len(p["blocks"][w]) >= 3]
        sd, dof = _pooled_sd(groups)
        if sd is not None:
            blk[str(w)] = {"sd_of_block_mean": sd, "degrees_of_freedom": dof,
                           "blocks": int(sum(len(g) for g in groups)), "pairs": int(len(groups))}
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
            "mean_level_median": float(t["mean_level"].median()),
            "w_week_mean": blk}


def block_sd(summary):
    return {int(w): v["sd_of_block_mean"] for w, v in summary.get("w_week_mean", {}).items()}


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
    rows = []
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
    return pd.DataFrame(rows), int(len(idx))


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
def monitor_pairs(ds, frame, model):
    """Pairs of Texas EPA monitors inside one city. The model is trained on
    sensors through TRAIN_LAST_YEAR; only later monitor-days count. A monitor
    never enters the model's inputs, so a pair's predicted difference is not
    pushed around by the pair's own readings."""
    mon = monitors.Monitors(ds, frame, pool="all")
    est, nb, _ = monitors.predict(ds, mon, model, 0.0)
    refs = mon.references(ds, 0.0, nb, with_kriging=True, train_through=C.TRAIN_LAST_YEAR)
    vals = {"obs": mon.y, "model": est, "kriging": refs["kriging"], "idw": refs["idw"]}
    test = (mon.year > C.TRAIN_LAST_YEAR) & np.isfinite(est) & np.isfinite(refs["kriging"])
    A = {k: np.full((ds.T, mon.Q), np.nan) for k in vals}
    for k, v in vals.items():
        A[k][mon.r[test], mon.q[test]] = v[test]
    out = {}
    everything = []
    for city, (lat, lon, rad) in C.CITIES.items():
        sites = np.where(mon.tx & (haversine_km(mon.lat, mon.lon, lat, lon) <= rad))[0]
        rows = []
        for x in range(len(sites)):
            for y in range(x + 1, len(sites)):
                i, j = sites[x], sites[y]
                both = np.isfinite(A["obs"][:, i]) & np.isfinite(A["obs"][:, j])
                if both.sum() < MIN_PAIR_DAYS:
                    continue
                rows.append({"city": city, "a": int(i), "b": int(j), "km": float(mon.Dmm[i, j]), "days": int(both.sum()),
                             **{k: float((A[k][both, i] - A[k][both, j]).mean()) for k in A}})
        t = pd.DataFrame(rows)
        everything.append(t)
        out[city] = dict({"monitors": int(len(sites))}, **_pair_agreement(t))
    out["all_four_cities"] = _pair_agreement(pd.concat(everything, ignore_index=True))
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
def detectable(block_sd_by_week, disagreements):
    """For each test length W and number of sensors per site, the smallest
    disagreement between two frozen predictions that one pair can settle: the
    midpoint between the predictions must lie at least Z_ONE_SIDED standard
    errors from the truth (a 5% chance of naming the wrong method when one of
    them is right). Two designs:

      crossover        the units swap sites halfway, so each unit's constant
                       offset cancels: SE = SD(W-week mean) / sqrt(k)
      colocate_first   the units stand side by side for COLOCATION_WEEKS, then
                       are deployed for W weeks: the offset learned side by
                       side carries its own error, SE^2 = (SD_W^2 + SD_C^2) / k

    `disagreements` are the DFW pairs' |model - kriging| values; the share of
    them at or above the detectable size is reported."""
    d = np.asarray(disagreements, float)
    cal = block_sd_by_week.get(COLOCATION_WEEKS)
    out = {}
    for w in WEEKS:
        if w not in block_sd_by_week:
            continue
        row = {}
        for k in SENSORS_PER_SITE:
            se_x = block_sd_by_week[w] / np.sqrt(k)
            cell = {"crossover": {"standard_error": float(se_x),
                                  "smallest_disagreement": float(2 * Z_ONE_SIDED * se_x)}}
            if cal is not None:
                se_c = float(np.sqrt((block_sd_by_week[w] ** 2 + cal ** 2) / k))
                cell["colocate_first"] = {"standard_error": se_c, "smallest_disagreement": float(2 * Z_ONE_SIDED * se_c)}
            for v in cell.values():
                v["dfw_pairs_disagreeing_at_least_this_much"] = int((d >= v["smallest_disagreement"]).sum())
                v["share_of_dfw_pairs"] = float((d >= v["smallest_disagreement"]).mean()) if len(d) else None
            row[str(k)] = cell
        out[str(w)] = row
    return out


def noisy_sign_test(block_sd_by_week, sizes, weeks=12, sensors_per_site=3):
    """When one pair cannot be settled, many pairs still can: if one method is
    exactly right and the other is off by `size`, the measurement lands nearer
    the right one with probability Phi(size / (2 SE)). This gives that
    probability and the pairs a sign test then needs, for a crossover test of
    `weeks` weeks with `sensors_per_site` units per site."""
    if weeks not in block_sd_by_week:
        return None
    se = block_sd_by_week[weeks] / np.sqrt(sensors_per_site)
    out = {"weeks": weeks, "sensors_per_site": sensors_per_site, "design": "crossover",
           "standard_error": float(se), "by_size_of_disagreement": {}}
    for label, size in sizes.items():
        pw = float(stats.norm.cdf(size / (2.0 * se)))
        out["by_size_of_disagreement"][label] = dict({"disagreement_ug_m3": float(size),
                                                      "chance_the_right_method_is_nearer": pw},
                                                     **pairs_needed(pw, n_max=5000))
    return out


def pairs_needed(p, alpha=ALPHA, power=POWER, n_max=400):
    """Smallest number of pairs for an exact two-sided sign test to reject
    "each method is closer half the time" with the given power, when one
    method is truly closer in a share p of pairs."""
    for n in range(5, n_max + 1):
        # two-sided rejection region: k <= lo or k >= hi, each tail at most alpha / 2
        hi = int(stats.binom.isf(alpha / 2, n, 0.5)) + 1
        lo = n - hi
        pw = float(stats.binom.sf(hi - 1, n, p) + stats.binom.cdf(lo, n, p))
        if pw >= power:
            return {"pairs": n, "power": pw, "reject_if_wins_at_least": hi}
    return {"pairs": None}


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
    dfw, n_city = dfw_pairs(ds, model, seed)
    summ = summarize_pairs(dfw, as_is.get("offset_between_units_sd"))
    dis = (dfw["model"] - dfw["kriging"]).abs().to_numpy()
    summ["largest_disagreement_model_vs_kriging"] = float(dis.max()) if len(dis) else None
    out = {"written_by": "python -m pipeline.validation.hotspot_power", **provenance.stamp(),
           "dataset": "v4", "model": model, "seed": seed,
           "readings_used_for_noise": "days at or below %g ug/m3 for both sensors" % C.PM25_TRAIN_CAP,
           "A_noise_between_close_sensors": {
               "definition": "pairs of screened sensors with at least %d common days; the pair's constant offset "
                             "is removed (a co-location or a crossover removes it); a W-week mean is the mean "
                             "over a block of 7 x W calendar days with at least %d%% of its days present"
                             % (MIN_COMMON_DAYS, round(100 * BLOCK_COVERAGE)),
               "by_distance": bins,
               "network_as_it_is": dict(as_is, what="every pair within %g km" % COLOCATED_KM),
               "network_as_it_is_with_every_reading": dict(as_is_all, what="the same pairs, days above the cap included"),
               "well_matched_units": dict(matched, what="pairs within %g km whose daily readings correlate at %g or "
                                                        "better" % (MATCHED_KM, MATCHED_R))},
           "B_dfw_pairs": {
               "definition": "pairs of %s sensors %g to %g km apart with at least %d common scored days; "
                             "predictions are held out (%s: DFW never seen in training, its sensors live "
                             "as neighbours)" % (CITY, PAIR_KM[0], PAIR_KM[1], MIN_PAIR_DAYS, PROTO),
               "dfw_sensors": n_city, **summ},
           "D_epa_monitor_pairs": {
               "definition": "pairs of Texas EPA monitors inside one city with at least %d common days after %d; "
                             "the model is trained on sensors through %d and every sensor is available as a "
                             "neighbour" % (MIN_PAIR_DAYS, C.TRAIN_LAST_YEAR, C.TRAIN_LAST_YEAR),
               **monitor_pairs(ds, frame, model)},
           "C_power": {
               "alpha": ALPHA, "power": POWER, "colocation_weeks": COLOCATION_WEEKS,
               "rule_for_one_pair": "the midpoint between the two frozen predictions lies at least %.3f standard "
                                    "errors from the truth" % Z_ONE_SIDED,
               "smallest_disagreement_one_pair_can_settle": {
                   "well_matched_units": detectable(block_sd(matched), dis),
                   "network_as_it_is": detectable(block_sd(as_is), dis)},
               "pairs_for_a_sign_test": {("%g" % p): pairs_needed(p) for p in WIN_RATES},
               "sign_test_when_single_pairs_stay_noisy": {
                   "well_matched_units": noisy_sign_test(block_sd(matched), dict(
                       summ["abs_disagreement_model_vs_kriging"], largest=summ["largest_disagreement_model_vs_kriging"]))}}}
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
            print("  %-18s %3d pairs, daily r %.3f, daily SD %.2f, unit offset SD %s, W-week SD %s" % (
                name, b["pairs"], b["correlation_of_daily_readings_median"], b["sd_daily_difference_median"],
                "%.2f" % b["offset_between_units_sd"] if b["offset_between_units_sd"] else "-",
                {w: round(v["sd_of_block_mean"], 2) for w, v in b["w_week_mean"].items()}))
    print("  DFW pairs:", B["pairs"], "disagreement", {k: round(v, 2) for k, v in
                                                       B["abs_disagreement_model_vs_kriging"].items()},
          "largest %.2f" % B["largest_disagreement_model_vs_kriging"])
    for city, v in out["D_epa_monitor_pairs"].items():
        if isinstance(v, dict) and v.get("pairs", 0) >= 3:
            print("  EPA monitor pairs %-16s %3d pairs: sign right model %.2f kriging %.2f idw %.2f | r model %+.2f kriging %+.2f" % (
                city, v["pairs"], v["share_of_pairs_with_the_sign_right_model"], v["share_of_pairs_with_the_sign_right_kriging"],
                v["share_of_pairs_with_the_sign_right_idw"], v["correlation_of_model_difference_with_observed"],
                v["correlation_of_kriging_difference_with_observed"]))
    for name, tab in Cp["smallest_disagreement_one_pair_can_settle"].items():
        for w in ("4", "12"):
            if w in tab:
                print("  %-18s %2s weeks: %s" % (name, w, {k: {d: (round(v[d]["smallest_disagreement"], 2),
                                                                    v[d]["dfw_pairs_disagreeing_at_least_this_much"])
                                                                for d in v} for k, v in tab[w].items()}))
    print("  pairs for a sign test:", {k: v["pairs"] for k, v in Cp["pairs_for_a_sign_test"].items()})
    print("wrote", p)


if __name__ == "__main__":
    sys.exit(main())
