"""The sensor-placement figures quoted in the AGU abstract, checked against what
this repository can regenerate. Read-only: nothing in the repository changes.

    python -m pipeline.validation.placement_claims

The abstract quotes an approximation ratio, a qubit count, a coverage gain, a
"times" ratio and a mean demographic-index percentile of the proposed sites.
This script measures, with the repository's own code and files:

  coverage     share of Texas census tracts within RADIUS_MI of an existing
               PurpleAir sensor, for the retired 240-sensor list
               (p2_processed.xls, the list the placement code used until
               October 2026) and for the current list (models/training_sensors.json)
  solvers      the current solver (backend/quantum/qubo_solver.py) and the last
               solver before the October rewrite (git LEGACY_SOLVER_AT), each on
               the sensor list of its time; the tract PM2.5 of any past day is not
               stored, so two stand-in fields are used (flat, and an inverse-
               distance map of models/sensor_recent_pm.json); the legacy solver
               gets the model-error residuals of git LEGACY_RESIDUALS_AT, unknown
               tracts at 0 as that code did
  optimum      for the current solver, the exact optimum of its own objective on
               its candidate pool (a mixed-integer program), and the ratio of the
               delivered answer, and of the best raw annealing sample, to it
  history      every commit whose code adds or removes the words "qubit" or
               "approximation ratio", and whether any is in the code now

Writes docs/validation/results/placement_claims.json.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time

import numpy as np
import pandas as pd

from . import analysis, config as C, provenance

RADIUS_MI = 10.0
K_SITES = 25
SPACING_MI = 8.0
NUM_READS = 500
TOP_CANDIDATES = 120          # what backend/placement.py passes
FLAT_PM = 9.0
LEGACY_SOLVER_AT = "5c80d12^"
LEGACY_RESIDUALS_AT = "3d2139d"
CODE_GLOBS = ("*.py", "*.js", "*.jsx", "*.ts", "*.tsx")
SEARCH = {"qubit": "[Qq]ubit", "approximation_ratio": "[Aa]pproximation.[Rr]atio",
          "control_the_annealer_class": "SimulatedAnnealingSampler"}   # known to be there: the search works
NOT_SEARCHED = (":(exclude)pipeline/validation/placement_claims.py",     # this file names them
                ":(exclude)tests/test_placement_claims.py")


def _git(*args):
    return subprocess.run(["git", *args], cwd=C.ROOT, capture_output=True, text=True, check=True).stdout


def _solver_module(rev=None):
    """The current solver, or the file as it was at git revision rev."""
    sys.path.insert(0, C.ROOT)
    if rev is None:
        from backend.quantum import qubo_solver
        return qubo_solver
    d = tempfile.mkdtemp(prefix="legacy_solver_")
    p = os.path.join(d, "qubo_solver_legacy.py")
    with open(p, "w") as f:
        f.write(_git("show", "%s:backend/quantum/qubo_solver.py" % rev))
    spec = importlib.util.spec_from_file_location("qubo_solver_legacy", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def tracts_table():
    lk = pd.read_parquet(os.path.join(C.ROOT, "backend", "static", "tract_lookup.parquet"))
    lk["GEOID"] = lk["GEOID"].astype(str).str.zfill(11)
    return lk


def legacy_sensors():
    df = pd.read_csv(os.path.join(C.ROOT, "p2_processed.xls"), encoding="utf-8-sig", low_memory=False,
                     usecols=["sensor_id", "latitude", "longitude", "city"])
    s = df.drop_duplicates("sensor_id").dropna(subset=["latitude", "longitude"])
    return s


def current_sensors():
    with open(os.path.join(C.ROOT, "models", "training_sensors.json")) as f:
        return pd.DataFrame(json.load(f)).rename(columns={"lat": "latitude", "lon": "longitude"})


def coverage(qs, lk, sensors):
    d = qs._vectorized_min_dist(lk["lat"].to_numpy(float), lk["lon"].to_numpy(float),
                                sensors["latitude"].to_numpy(float), sensors["longitude"].to_numpy(float))
    n = int(len(lk))
    return {"sensors": int(len(sensors)), "tracts": n, "covered": int((d <= RADIUS_MI).sum()),
            "share_covered": float((d <= RADIUS_MI).mean())}


def pm_fields(qs, lk):
    with open(os.path.join(C.ROOT, "models", "sensor_recent_pm.json")) as f:
        recent = json.load(f)
    s_lat = np.array([r["lat"] for r in recent], float)
    s_lon = np.array([r["lon"] for r in recent], float)
    s_pm = np.array([r["recent_mean_pm25"] for r in recent], float)
    ok = np.isfinite(s_pm)
    s_lat, s_lon, s_pm = s_lat[ok], s_lon[ok], s_pm[ok]
    t_lat, t_lon = lk["lat"].to_numpy(float), lk["lon"].to_numpy(float)
    idw = np.empty(len(lk))
    for a in range(0, len(lk), 1024):
        d = qs._cross_dist_matrix(t_lat[a:a + 1024], t_lon[a:a + 1024], s_lat, s_lon)
        idx = np.argsort(d, axis=1)[:, :8]
        dd = np.take_along_axis(d, idx, axis=1)
        w = 1.0 / np.maximum(dd, 1.0) ** 2
        idw[a:a + 1024] = (w * s_pm[idx]).sum(axis=1) / w.sum(axis=1)
    return {"flat": np.full(len(lk), FLAT_PM), "idw_of_recent_sensor_means": idw}


def _ej(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if np.isnan(f) else round(f, 1)


def tract_dicts(lk, pm):
    return [{"geoid": g, "lat": round(float(la), 6), "lon": round(float(lo), 6), "pm25": round(float(p), 2),
             "ejf_score": _ej(e), "county": str(c)}
            for g, la, lo, p, e, c in zip(lk["GEOID"], lk["lat"], lk["lon"], pm, lk["ejf_score"], lk["CNTY_NAME"])]


def run_solver(qs, tracts, existing, md):
    t0 = time.time()
    q = qs.solve_quantum(tracts, k=K_SITES, num_reads=NUM_READS, top_candidates=TOP_CANDIDATES,
                         proximity_threshold_miles=SPACING_MI, existing_sensors=existing, model_disagreement=md)
    wall = time.time() - t0
    cov = qs.compute_coverage(tracts, q["selected_tracts"], radius_miles=RADIUS_MI, existing_sensors=existing)
    sel = q["selected_tracts"]
    quart = cov.get("coverage_by_ej_quartile", {})
    q1 = next((v for k, v in quart.items() if k.startswith("Q1")), None)
    q4 = next((v for k, v in quart.items() if k.startswith("Q4")), None)
    out = {"binary_variables": int(q["num_candidates"]), "sites": int(q["num_sensors"]),
           "seconds": round(wall, 2),
           "share_covered_before": cov["existing_covered"] / cov["total_tracts"],
           "share_covered_after": cov["pct_covered"] / 100.0,
           "new_tracts_covered": int(cov["new_covered"]),
           "mean_demographic_index_percentile_of_sites": float(np.mean([t.get("ejf_score", 0.0) or 0.0 for t in sel])),
           "new_tracts_covered_highest_quartile": int(q4["new_covered"]) if q4 else None,
           "new_tracts_covered_lowest_quartile": int(q1["new_covered"]) if q1 else None}
    if q1 and q4 and q1["new_covered"]:
        out["ratio_highest_to_lowest_quartile"] = q4["new_covered"] / q1["new_covered"]
    return out, q


def pool_optimum(qs, tracts, existing, md, q):
    """Exact optimum of the current solver's QUBO on its own candidate pool."""
    from scipy.optimize import Bounds, LinearConstraint, milp
    from scipy.sparse import lil_matrix
    scores, scores_array, need = qs.compute_tract_scores(tracts, existing, md)
    lats = np.array([t["lat"] for t in tracts]); lons = np.array([t["lon"] for t in tracts])
    eligible = qs._eligible_mask(tracts, qs._min_dist_to_sensors(lats, lons, existing), SPACING_MI)
    cand = qs._select_diverse_candidates(tracts, scores_array, need, top_n=TOP_CANDIDATES, eligible=eligible)
    m = len(cand)
    r = scores_array[cand]
    dm = qs._pairwise_dist_matrix(lats[cand], lons[cand])
    _, _, J = qs._build_placement_qubo(r, need[cand], dm, K_SITES, SPACING_MI, RADIUS_MI)
    close = (dm < SPACING_MI) & ~np.eye(m, dtype=bool)

    def objective(sel):
        sel = list(sel)
        return float(-r[sel].sum() + J[np.ix_(sel, sel)].sum() / 2.0)

    pairs = [(i, j) for i in range(m) for j in range(i + 1, m) if J[i, j] > 0 and not close[i, j]]
    cpairs = [(i, j) for i in range(m) for j in range(i + 1, m) if close[i, j]]
    nv = m + len(pairs)
    c = np.concatenate([-r, np.array([J[i, j] for i, j in pairs])])
    A = lil_matrix((1 + len(pairs) + len(cpairs), nv))
    lo, hi = np.empty(A.shape[0]), np.empty(A.shape[0])
    A[0, :m] = 1
    lo[0] = hi[0] = K_SITES
    row = 1
    for p, (i, j) in enumerate(pairs):            # y_ij >= x_i + x_j - 1
        A[row, i] = A[row, j] = 1
        A[row, m + p] = -1
        lo[row], hi[row] = -np.inf, 1
        row += 1
    for i, j in cpairs:                           # spacing: x_i + x_j <= 1
        A[row, i] = A[row, j] = 1
        lo[row], hi[row] = -np.inf, 1
        row += 1
    sol = milp(c, constraints=LinearConstraint(A.tocsr(), lo, hi),
               integrality=np.r_[np.ones(m), np.zeros(len(pairs))], bounds=Bounds(0, 1),
               options={"time_limit": 60.0})
    opt = [int(v) for v in np.where(np.round(sol.x[:m]) == 1)[0]]
    g2l = {tracts[int(g)]["geoid"]: i for i, g in enumerate(cand)}
    delivered = [g2l[t["geoid"]] for t in q["selected_tracts"]]
    e_opt = objective(opt)
    return {"candidates": int(m), "solver_status": int(sol.status),
            "ratio_delivered_to_optimum": objective(delivered) / e_opt,
            "ratio_best_raw_annealing_sample_to_optimum":
                (q["anneal_best_energy"] / e_opt) if q.get("anneal_best_energy") is not None else None,
            "sites_shared_with_optimum": len(set(opt) & set(delivered))}


def history():
    out = {}
    for name, rx in SEARCH.items():
        commits = _git("log", "--all", "--format=%h", "-G", rx, "--", *CODE_GLOBS, *NOT_SEARCHED).split()
        now = subprocess.run(["git", "grep", "-l", "-E", rx, "HEAD", "--", *CODE_GLOBS, *NOT_SEARCHED], cwd=C.ROOT,
                             capture_output=True, text=True).stdout.split()
        out[name] = {"pattern": rx, "commits_whose_code_adds_or_removes_it": len(commits),
                     "commits": commits, "code_files_with_it_now": len(now), "files": now}
    return out


def build():
    cur = _solver_module()
    old = _solver_module(LEGACY_SOLVER_AT)
    lk = tracts_table()
    leg, now = legacy_sensors(), current_sensors()
    fields = pm_fields(cur, lk)
    with open(os.path.join(C.ROOT, "models", "loso_residuals.json")) as f:
        res_now = json.load(f)
    res_old = json.loads(_git("show", "%s:models/loso_residuals.json" % LEGACY_RESIDUALS_AT))
    md_now = np.array([res_now.get(g, np.nan) for g in lk["GEOID"]], float)
    md_old = np.array([res_old.get(g, 0.0) for g in lk["GEOID"]], float)
    ex_old = [{"lat": float(a), "lon": float(b)} for a, b in zip(leg["latitude"], leg["longitude"])]
    ex_now = [{"lat": float(a), "lon": float(b)} for a, b in zip(now["latitude"], now["longitude"])]
    out = {"written_by": "python -m pipeline.validation.placement_claims", **provenance.stamp(),
           "radius_miles": RADIUS_MI, "sites": K_SITES, "spacing_miles": SPACING_MI,
           "legacy_solver_at": LEGACY_SOLVER_AT, "legacy_residuals_at": LEGACY_RESIDUALS_AT,
           "existing_coverage": {
               "legacy_240_list": dict(coverage(cur, lk, leg),
                                       cities=leg["city"].value_counts().to_dict()),
               "current_list": coverage(cur, lk, now)},
           "legacy_solver": {}, "current_solver": {}}
    for name, pm in fields.items():
        tr = tract_dicts(lk, pm)
        out["legacy_solver"][name], _ = run_solver(old, tr, ex_old, md_old)
        rec, q = run_solver(cur, tr, ex_now, md_now)
        rec["pool_optimum"] = pool_optimum(cur, tr, ex_now, md_now, q)
        out["current_solver"][name] = rec
    out["history"] = history()
    return out


def main(argv=None):
    out = build()
    p = analysis.write_json(out, "placement_claims.json")
    e = out["existing_coverage"]
    print("coverage within %g mi: legacy list %.1f%%, current list %.1f%%"
          % (RADIUS_MI, 100 * e["legacy_240_list"]["share_covered"], 100 * e["current_list"]["share_covered"]))
    for k in ("legacy_solver", "current_solver"):
        for f, v in out[k].items():
            print(" %-15s %-28s vars %d, %.1f%% -> %.1f%%, mean EJ %.1f, Q4/Q1 %s%s" % (
                k, f, v["binary_variables"], 100 * v["share_covered_before"], 100 * v["share_covered_after"],
                v["mean_demographic_index_percentile_of_sites"], v.get("ratio_highest_to_lowest_quartile"),
                (", delivered/optimum %.3f, raw anneal/optimum %.3f" % (
                    v["pool_optimum"]["ratio_delivered_to_optimum"],
                    v["pool_optimum"]["ratio_best_raw_annealing_sample_to_optimum"])) if "pool_optimum" in v else ""))
    for k, v in out["history"].items():
        print(" history %-20s commits %d, code files now %d" % (k, v["commits_whose_code_adds_or_removes_it"],
                                                                 v["code_files_with_it_now"]))
    print("wrote", os.path.relpath(p, C.ROOT))


if __name__ == "__main__":
    main()
