"""D5: redo the comparison against the EPA PurpleAir humidity correction with
the humidity the formula was built for.

    python -m pipeline.validation.epa_formula_recheck <backtest dir>

<backtest dir> is a scratch directory holding a finished run of
pipeline/calibration_backtest (README there): monitor_days.parquet and
results/{tuning_model.json, shipped_preds.parquet, preds_model.parquet}.

The EPA formula (AirNow Fire and Smoke Map, Barkjohn 2021 below 30 ug/m3) takes
the PurpleAir's OWN humidity reading, which runs dry because the sensor case is
warm. The published backtest fed it outdoor humidity from the weather archive
(build_dataset.py: rh = humidity), which is higher, so the formula subtracted
too much. Three humidity inputs are scored here with the backtest's own code
(evaluate.py, unmodified), on the same monitor-days and folds:

    outdoor            as published
    onboard_else_adj   the onboard humidity of the nearest PurpleAir that
                       reported one that day, if it is within NEAR_KM of the
                       monitor; otherwise outdoor humidity lowered by the
                       measured gap
    adjusted           outdoor humidity lowered by the measured gap everywhere
    onboard_else_line  as onboard_else_adj, but where no onboard reading is
                       near, the onboard humidity predicted from outdoor
                       humidity by the straight line fitted on the same
                       sensor-days (a constant gap ignores that the gap
                       grows with humidity)
    line               that fitted line everywhere

The two ways of filling in (a constant gap, a fitted line) are both reported
because neither is the sensor's own reading; how far the scores move between
them is the sensitivity to that choice.

Onboard humidity exists in this repo only in p2_processed.xls (2025, 240
sensors): its humidity, temperature (deg F) and pressure columns are the
sensor's own readings. The gap is measured on the sensor-days where that file
and the weather archive both have a value.

The calibration that shipped does not use humidity, so its scores do not move.
What can move is its margin over the formula, alone (M1) and with the same
residual surface (M5).

Writes docs/validation/results/epa_formula_recheck.json.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import numpy as np
import pandas as pd

from . import config as C, provenance
from .data import haversine_km

SCRIPTS = os.path.join(C.PIPE, "calibration_backtest", "scripts")
PUBLISHED = os.path.join(C.PIPE, "calibration_backtest", "results", "verify_shipped.json")
LEGACY = os.path.join(C.ROOT, "p2_processed.xls")
V3 = os.path.join(C.ROOT, "8-8-26 huge retrain", "dataset", "p2_processed_v3.parquet")
OUT = os.path.join(C.RESULTS, "epa_formula_recheck.json")
NEAR_KM = 25.0
N_BOOT = 2000
VARIANTS = ["outdoor", "onboard_else_adj", "adjusted", "onboard_else_line", "line"]
SHOW = ["SHIPPED", "M0", "M1_eq4", "M1_eq4_rh65", "M4f", "M5", "MO"]


def onboard_table():
    leg = pd.read_csv(LEGACY, encoding="utf-8-sig", low_memory=False,
                      usecols=["sensor_id", "date", "humidity", "temperature", "latitude", "longitude"])
    leg["date"] = pd.to_datetime(leg["date"], errors="coerce").dt.normalize()
    leg = leg.dropna(subset=["date", "humidity"])
    leg["sensor_id"] = leg["sensor_id"].astype("int64")
    # a stuck or absent humidity sensor reports 0 or 100 for the whole day
    leg = leg[(leg["humidity"] > 0) & (leg["humidity"] < 100)]
    return leg.rename(columns={"humidity": "rh_onboard", "temperature": "temp_onboard_f"})


def measure_gap(leg):
    v3 = pd.read_parquet(V3, columns=["sensor_id", "date", "humidity", "weather_source"])
    v3["date"] = pd.to_datetime(v3["date"]).dt.normalize()
    v3["sensor_id"] = v3["sensor_id"].astype("int64")
    m = leg.merge(v3, on=["sensor_id", "date"]).dropna(subset=["humidity", "rh_onboard"])
    d = m["humidity"] - m["rh_onboard"]
    slope, icpt = np.polyfit(m["humidity"], m["rh_onboard"], 1)
    out = {"sensor_days": int(len(m)), "sensors": int(m.sensor_id.nunique()),
           "outdoor_mean": float(m["humidity"].mean()), "onboard_mean": float(m["rh_onboard"].mean()),
           "gap_mean": float(d.mean()), "gap_median": float(d.median()),
           "gap_sd": float(d.std()), "corr": float(np.corrcoef(m["humidity"], m["rh_onboard"])[0, 1]),
           "onboard_on_outdoor_line": {"slope": float(slope), "intercept": float(icpt)},
           "formula_shift_ug_m3_from_gap": float(0.0862 * d.mean()),
           "by_weather_source": {str(k): {"sensor_days": int(len(g)), "gap_mean": float((g.humidity - g.rh_onboard).mean()),
                                          "outdoor_mean": float(g.humidity.mean())}
                                 for k, g in m.groupby(m["weather_source"].fillna("none"))}}
    return out


def nearest_onboard(days, leg):
    """Onboard humidity of the nearest sensor that reported one that day."""
    rh = np.full(len(days), np.nan)
    km = np.full(len(days), np.nan)
    by_day = dict(tuple(leg.groupby("date")))
    for d, idx in days.groupby("date").groups.items():
        g = by_day.get(d)
        if g is None:
            continue
        idx = np.asarray(idx)
        D = haversine_km(days.loc[idx, "lat"].to_numpy(float)[:, None], days.loc[idx, "lon"].to_numpy(float)[:, None],
                         g["latitude"].to_numpy(float)[None, :], g["longitude"].to_numpy(float)[None, :])
        j = D.argmin(1)
        rh[idx] = g["rh_onboard"].to_numpy(float)[j]
        km[idx] = D[np.arange(len(idx)), j]
    return rh, km


def _sha256(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def run_evaluate(src, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    done = os.path.join(out_dir, "tuning_model.json")
    if os.path.exists(done) and os.path.getmtime(done) > os.path.getmtime(src):
        return
    subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "evaluate.py"), src, out_dir, "model"],
                   check=True, cwd=C.ROOT, stdout=subprocess.DEVNULL)


def best(tun, fam):
    """The family's variant chosen on the tuning period, as the backtest does."""
    cands = [c for c in tun["train"]["P1"] if c.startswith(fam + "_L")]
    return min(cands, key=lambda c: tun["train"]["P1"][c] + tun["train"]["P2"][c])


def boot(e, by, n_boot=N_BOOT, seed=0):
    """Interval for mean(a) - mean(b), resampling whole groups (days or sites)."""
    g = e.groupby(by).agg(n=("a", "size"), a=("a", "sum"), b=("b", "sum"))
    n, a, b = g["n"].to_numpy(float), g["a"].to_numpy(), g["b"].to_numpy()
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(g), size=(n_boot, len(g)))
    diff = (a[idx].sum(1) - b[idx].sum(1)) / n[idx].sum(1)
    lo, hi = np.percentile(diff, [2.5, 97.5])
    return [float(lo), float(hi)]


def main(argv=None):
    bt = (argv or sys.argv[1:])[0]
    base = pd.read_parquet(os.path.join(bt, "monitor_days.parquet"))
    base["date"] = pd.to_datetime(base["date"]).dt.normalize()
    leg = onboard_table()
    gap = measure_gap(leg)
    rh_on, km = nearest_onboard(base[["date", "lat", "lon"]].reset_index(drop=True), leg)
    has = np.isfinite(rh_on) & (km <= NEAR_KM)
    shift = gap["gap_mean"]
    adj = np.clip(base["humidity"].to_numpy(float) - shift, 0.0, 100.0)
    ln = gap["onboard_on_outdoor_line"]
    lin = np.clip(ln["intercept"] + ln["slope"] * base["humidity"].to_numpy(float), 0.0, 100.0)
    rh = {"outdoor": base["humidity"].to_numpy(float),
          "onboard_else_adj": np.where(has, rh_on, adj), "adjusted": adj,
          "onboard_else_line": np.where(has, rh_on, lin), "line": lin}
    test = (base["date"] >= pd.Timestamp("2025-01-01")).to_numpy() & base["state"].eq("Texas").to_numpy()
    out = {"written_by": "python -m pipeline.validation.epa_formula_recheck", **provenance.stamp(),
           "backtest_monitor_days_sha256": _sha256(os.path.join(bt, "monitor_days.parquet")),
           "humidity_gap": gap, "near_km": NEAR_KM,
           "onboard_available": {
               "monitor_days_all": int(has.sum()), "share_all": float(has.mean()),
               "texas_test_monitor_days": int(test.sum()), "texas_test_with_onboard": int((has & test).sum()),
               "share_texas_test": float((has & test).sum() / max(test.sum(), 1)),
               "median_km_when_used": float(np.median(km[has])) if has.any() else None,
               "rh_outdoor_mean_where_onboard": float(base["humidity"].to_numpy(float)[has & test].mean()),
               "rh_onboard_mean_where_onboard": float(rh_on[has & test].mean())},
           "variants": {}, "published": {}}
    vdir = os.path.join(bt, "rh_variants")
    os.makedirs(vdir, exist_ok=True)

    ship = pd.read_parquet(os.path.join(bt, "results", "shipped_preds.parquet"),
                           columns=["site_id", "date", "protocol", "truth", "SHIPPED", "scored", "is_tx", "period"])
    ship["date"] = pd.to_datetime(ship["date"]).dt.normalize()
    key = base[["site_id", "date"]].assign(onboard=has)
    for v in VARIANTS:
        src = os.path.join(vdir, "monitor_days_%s.parquet" % v)
        d = base.copy()
        d["rh"] = rh[v]
        if not os.path.exists(src) or not np.allclose(pd.read_parquet(src, columns=["rh"])["rh"], d["rh"], equal_nan=True):
            d.to_parquet(src, index=False)
        res_dir = os.path.join(vdir, "results_" + v)
        run_evaluate(src, res_dir)
        tun = json.load(open(os.path.join(res_dir, "tuning_model.json")))
        names = {"M0": "M0", "M1_eq4": "M1_eq4", "M1_eq4_rh65": "M1_eq4_rh65",
                 "M4f": best(tun, "M4f"), "M5": best(tun, "M5"), "MO": best(tun, "MO")}
        hp = pd.read_parquet(os.path.join(res_dir, "preds_model.parquet"),
                             columns=["site_id", "date", "protocol"] + list(names.values()))
        hp["date"] = pd.to_datetime(hp["date"]).dt.normalize()
        j = ship.merge(hp, on=["site_id", "date", "protocol"], validate="1:1").merge(key, on=["site_id", "date"])
        j = j[j["scored"] & j["is_tx"] & (j["period"] == "test")]
        block = {"rh_mean_texas_test": float(np.asarray(rh[v])[test].mean()),
                 "rh_fixed_used_by_M1_eq4_rh65": tun["rh_fixed"], "chosen": names, "protocols": {}}
        for proto in ("P1", "P2"):
            s = j[j["protocol"] == proto]
            rows = {}
            for label, col in [("SHIPPED", "SHIPPED")] + list(names.items()):
                err = s[col] - s["truth"]
                rows[label] = {"column": col, "n": int(len(s)), "mae": float(err.abs().mean()),
                               "bias": float(err.mean()), "rmse": float(np.sqrt((err ** 2).mean())),
                               "r": float(np.corrcoef(s[col], s["truth"])[0, 1])}
            diffs = {}
            for other in ("M1_eq4", "M5", "MO"):
                e = pd.DataFrame({"date": s["date"], "site": s["site_id"],
                                  "a": (s["SHIPPED"] - s["truth"]).abs(), "b": (s[names[other]] - s["truth"]).abs()})
                diffs["SHIPPED_minus_" + other] = {
                    "mae_diff": float(e["a"].mean() - e["b"].mean()),
                    "ci95_day_blocks": boot(e, "date"), "ci95_site_clusters": boot(e, "site"),
                    "sites_where_shipped_better": int((e.groupby("site")["a"].mean() < e.groupby("site")["b"].mean()).sum()),
                    "sites": int(e["site"].nunique())}
            sub = s[s["onboard"]]
            only = {}
            if len(sub) > 200:
                for label, col in [("SHIPPED", "SHIPPED"), ("M1_eq4", "M1_eq4"), ("M5", names["M5"])]:
                    err = sub[col] - sub["truth"]
                    only[label] = {"n": int(len(sub)), "mae": float(err.abs().mean()), "bias": float(err.mean())}
            block["protocols"][proto] = {"methods": rows, "differences": diffs,
                                         "where_real_onboard_humidity_exists": only}
        out["variants"][v] = block
        print("\nhumidity input: %s (Texas test mean %.1f%%)" % (v, block["rh_mean_texas_test"]))
        for proto in ("P1", "P2"):
            r = block["protocols"][proto]["methods"]
            dd = block["protocols"][proto]["differences"]
            print("  %s  " % proto + "  ".join("%s %.3f" % (k, r[k]["mae"]) for k in SHOW))
            print("      formula alone bias %+.2f | shipped - (formula + surface) %+.3f, day blocks [%+.3f, %+.3f], "
                  "site clusters [%+.3f, %+.3f]" % (
                      r["M1_eq4"]["bias"], dd["SHIPPED_minus_M5"]["mae_diff"], *dd["SHIPPED_minus_M5"]["ci95_day_blocks"],
                      *dd["SHIPPED_minus_M5"]["ci95_site_clusters"]))

    pub = json.load(open(PUBLISHED))
    for proto in ("P1", "P2"):
        t = pub["tables"]["test"][proto]
        out["published"][proto] = {k: {"mae": t[k]["mae"], "bias": t[k]["bias"], "n": t[k]["n"]}
                                   for k in t if k.startswith(("SHIPPED", "M0", "M1_eq4", "M4f", "M5", "MO"))}
    # does the ranking hold every way the humidity can be supplied?
    verdict = {}
    for proto in ("P1", "P2"):
        verdict[proto] = {}
        for v in VARIANTS:
            m = out["variants"][v]["protocols"][proto]["methods"]
            d = out["variants"][v]["protocols"][proto]["differences"]
            verdict[proto][v] = {
                "shipped_beats_formula_alone": bool(m["SHIPPED"]["mae"] < m["M1_eq4"]["mae"]),
                "shipped_beats_formula_plus_surface": bool(m["SHIPPED"]["mae"] < m["M5"]["mae"]),
                "margin_over_formula_plus_surface": d["SHIPPED_minus_M5"]["mae_diff"],
                "site_cluster_interval_excludes_zero": bool(d["SHIPPED_minus_M5"]["ci95_site_clusters"][1] < 0
                                                            or d["SHIPPED_minus_M5"]["ci95_site_clusters"][0] > 0)}
    out["ranking"] = verdict
    os.makedirs(C.RESULTS, exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(out, f, indent=1)
    print("\nhumidity gap: outdoor %.1f%% vs onboard %.1f%% on %d sensor-days (gap %.1f points, about %.2f ug/m3 in the formula)"
          % (gap["outdoor_mean"], gap["onboard_mean"], gap["sensor_days"], gap["gap_mean"], gap["formula_shift_ug_m3_from_gap"]))
    print("wrote", os.path.relpath(OUT, C.ROOT))


if __name__ == "__main__":
    main()
