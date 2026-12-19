"""Phase 0 baseline: freeze what the repo looked like before the validation
rebuild changed anything.

Writes docs/validation/BASELINE.json with
  - the git commit, Python and library versions
  - SHA-256 and size of every data and model file the scores depend on
  - the test-suite summary lines (backend pytest; frontend vitest if asked)
  - the reference distance-buffered CV scores printed by
    pipeline/validation/reference_cv.py (Appendix A of the Dec 2026 audit),
    with the three numbers the audit said to expect and whether each one
    reproduced within 0.005

Run from the repo root:
    python pipeline/validation/baseline.py                       # runs everything (about 15 min)
    python pipeline/validation/baseline.py --reference-log LOG   # reuse a saved reference_cv.py log
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import platform
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, "docs", "validation", "BASELINE.json")

FILES = [
    "p2_processed_v2.xls",
    "p2_processed.xls",
    "pipeline/purpleair_training_ready.parquet",
    "8-8-26 huge retrain/dataset/p2_processed_v3.parquet",
    "8-8-26 huge retrain/dataset/sensor_tx_membership.csv",
    "pipeline/sensor_tx_membership.csv",
    "pipeline/hms_smoke_by_sensor.parquet",
    "pipeline/airquality_by_cell.parquet",
    "pipeline/met_extra_by_cell.parquet",
    "pipeline/03_train_enhanced.py",
    "pipeline/neighbor_features.py",
    "models/ensemble.joblib",
    "models/metrics.json",
    "models/feature_names.json",
    "models/training_sensors.json",
    "models/sensor_recent_pm.json",
    "models/loso_residuals.json",
]
LIBS = ["numpy", "pandas", "scipy", "sklearn", "lightgbm", "xgboost", "catboost",
        "joblib", "pyarrow"]

# What the audit told us to expect from reference_cv.py, and the tolerance.
EXPECTED = {"LOSO-like, no buffer": 0.713, "buffer 100 km": 0.438,
            "DFW held out, live neighbours": 0.602}
TOL = 0.005

LINE = re.compile(
    r"^(?P<name>.+?)\s+n=\s*(?P<n>\d+) R2=(?P<r2>-?[\d.]+) RMSE=(?P<rmse>[\d.]+) "
    r"\| neighbour-mean R2=(?P<nbr>-?[\d.]+) \| statewide-day-mean R2=(?P<day>-?[\d.]+)")


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_reference(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        m = LINE.match(line.strip())
        if m:
            out[m["name"].strip()] = {
                "n": int(m["n"]), "r2": float(m["r2"]), "rmse": float(m["rmse"]),
                "neighbour_mean_r2": float(m["nbr"]), "statewide_day_mean_r2": float(m["day"]),
            }
    return out


def run(cmd: list[str], cwd: str) -> tuple[int, str]:
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    return p.returncode, (p.stdout + p.stderr)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--reference-log", help="saved stdout of reference_cv.py; omit to run it now")
    ap.add_argument("--frontend", action="store_true", help="also run the frontend tests (npx vitest run)")
    args = ap.parse_args()

    base = {"written_by": "pipeline/validation/baseline.py"}
    rc, head = run(["git", "rev-parse", "HEAD"], ROOT)
    base["git_commit"] = head.strip()
    rc, br = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], ROOT)
    base["git_branch"] = br.strip()
    base["python"] = platform.python_version()
    base["platform"] = platform.platform()
    base["libraries"] = {}
    for name in LIBS:
        try:
            base["libraries"][name] = importlib.import_module(name).__version__
        except Exception as e:  # recorded, not fatal
            base["libraries"][name] = "missing (%s)" % type(e).__name__

    base["files"] = {}
    for rel in FILES:
        p = os.path.join(ROOT, rel)
        base["files"][rel] = ({"sha256": sha256(p), "bytes": os.path.getsize(p)}
                              if os.path.exists(p) else None)

    rc, out = run([sys.executable, "-m", "pytest", "-q"], ROOT)
    tail = [ln for ln in out.strip().splitlines() if ln.strip()][-1]
    m = re.search(r"(\d+) passed", tail)
    f = re.search(r"(\d+) failed", tail)
    base["tests"] = {"backend_pytest": {"exit_code": rc, "summary": tail,
                                         "passed": int(m.group(1)) if m else 0,
                                         "failed": int(f.group(1)) if f else 0}}
    if args.frontend:
        rc, out = run(["npx", "--yes", "vitest", "run"], os.path.join(ROOT, "frontend"))
        clean = re.sub(r"\x1b\[[0-9;]*m", "", out)
        tests = re.search(r"Tests\s+(.*)", clean)
        m = re.search(r"Tests\s+.*?(\d+) passed", clean)
        base["tests"]["frontend_vitest"] = {
            "exit_code": rc, "summary": tests.group(0).strip() if tests else "no summary line",
            "passed": int(m.group(1)) if m else 0,
            "note": "vitest is not installed in frontend/node_modules; npx fetched it for this run",
        }

    if args.reference_log:
        with open(args.reference_log) as fh:
            text = fh.read()
        ref_src = os.path.relpath(os.path.abspath(args.reference_log), ROOT)
    else:
        rc, text = run([sys.executable, "pipeline/validation/reference_cv.py"], ROOT)
        ref_src = "run by baseline.py (exit %d)" % rc
    scores = parse_reference(text)
    checks = {}
    for name, want in EXPECTED.items():
        got = scores.get(name, {}).get("r2")
        checks[name] = {"expected_r2": want, "got_r2": got, "tolerance": TOL,
                        "reproduced": got is not None and abs(got - want) <= TOL}
    base["reference_cv"] = {
        "script": "pipeline/validation/reference_cv.py",
        "source": ref_src,
        "model": "RandomForestRegressor(n_estimators=80, max_features='sqrt', max_depth=12, "
                 "min_samples_leaf=12, random_state=42)",
        "table": "p2_processed_v2.xls through pipeline/03_train_enhanced.load_data()",
        "scores": scores,
        "expected_checks": checks,
        "all_reproduced": all(c["reproduced"] for c in checks.values()),
    }

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w") as fh:
        json.dump(base, fh, indent=2)
    print("wrote", os.path.relpath(OUT, ROOT))
    print(json.dumps(base["tests"], indent=2))
    print(json.dumps(base["reference_cv"]["expected_checks"], indent=2))
    if not base["reference_cv"]["all_reproduced"]:
        sys.exit("reference scores did NOT reproduce within %.3f; stop and find out why" % TOL)


if __name__ == "__main__":
    main()
