"""Why audit_reproduction.json moved at floating-point noise outside kriging.

As in float32_check.py: the prediction cache stores predictions as float32.
If the earlier file scored reloaded (float32) predictions and the re-run
scored fresh float64 ones, scoring the re-run's own cached predictions gives
the earlier file's values exactly.

    python docs/validation/logs/regen/float32_check_audit.py .   (from the repo root)
"""
import json, os, subprocess, sys
import numpy as np
wt = os.path.abspath(sys.argv[1])
sys.path.insert(0, wt)
from pipeline.validation import datasets, metrics, run
F = "docs/validation/results/audit_reproduction.json"
old = json.loads(subprocess.run(["git", "-C", wt, "show", "b7f4e298504a8d66710c5aa92d097e11e6f05db6:" + F],
                                capture_output=True, text=True, check=True).stdout)
new = json.load(open(os.path.join(wt, F)))
ds = datasets.get("production")
for proto in ("loso10", "block_b50", "year"):
    day = run.load_pred(ds, proto, "baseline:day_mean", 0)
    for m in ("rf80", "baseline:nearest", "baseline:idw"):
        p = run.load_pred(ds, proto, m, 0)          # float32 in the cache, as float
        if p is None or day is None:
            print(proto, m, "not in the cache")
            continue
        ok = np.isfinite(p)
        S = metrics.site_sums(ds.y[ok], p[ok], ds.si[ok], day[ok], ds.S)
        r2 = metrics.summarize(S, 0, 0)["r2"]
        o = old["protocols"][proto]["methods"][m]["r2"]
        n = new["protocols"][proto]["methods"][m]["r2"]
        print("%-10s %-17s from cache %.12f  old file %.12f  new file %.12f  cache == old: %s"
              % (proto, m, r2, o, n, r2 == o))
