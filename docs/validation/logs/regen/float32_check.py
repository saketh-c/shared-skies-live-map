"""Why v4_models.json moved in the seventh decimal after the re-run.

The prediction cache stores predictions as float32. The earlier file was put
together over several runs and scored some methods from reloaded (float32)
predictions; the re-run scored fresh float64 predictions in one pass. Scoring
the re-run's own cached predictions gives the earlier file's values exactly.

    python docs/validation/logs/regen/float32_check.py .   (from the repo root)
"""
import json, os, subprocess, sys
import numpy as np
wt = os.path.abspath(sys.argv[1])
sys.path.insert(0, wt)
from pipeline.validation import datasets, metrics, run
old = json.loads(subprocess.run(["git", "-C", wt, "show", "b7f4e298504a8d66710c5aa92d097e11e6f05db6:docs/validation/results/v4_models.json"], capture_output=True, text=True).stdout)
new = json.load(open(wt + "/docs/validation/results/v4_models.json"))
ds = datasets.get("v4")
day = run.load_pred(ds, "block_b50", "baseline:day_mean", 0)
for m in ("rf300", "lgbm", "cat"):
    p = run.load_pred(ds, "block_b50", m, 0)          # float32 in the cache, as float
    ok = np.isfinite(p)
    S = metrics.site_sums(ds.y[ok], p[ok], ds.si[ok], day[ok], ds.S)
    r2 = metrics.summarize(S, 0, 0)["r2"]
    print(m, "from cache %.12f  old file %.12f  new file %.12f" % (r2, old["protocols"]["block_b50"]["methods"][m]["r2"], new["protocols"]["block_b50"]["methods"][m]["r2"]))
