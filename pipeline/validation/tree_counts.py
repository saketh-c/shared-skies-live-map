"""How many trees early stopping chose, summarised from the results files.

    python -m pipeline.validation.tree_counts

Reads the per-fold fit records that every boosted-model run stores
(methods/<model>/fit_info) and writes docs/validation/results/tree_counts.json:
for each results file, protocol and model, the smallest, median and largest
number of trees over the folds and how many folds ran into the cap. D6 is
about exactly this: where the stopping set comes from decides the model's size.
"""
from __future__ import annotations

import glob
import json
import os
import sys

import numpy as np

from . import analysis, config as C, provenance


def summarise(fit_info):
    trees = [int(f["trees"]) for f in fit_info if isinstance(f.get("trees"), (int, float))]
    if not trees:
        return None
    return {"folds": len(trees), "min": int(min(trees)), "median": float(np.median(trees)), "max": int(max(trees)),
            "folds_at_the_cap": int(sum(bool(f.get("hit_cap")) for f in fit_info)),
            "stopped_on": sorted({str(f.get("stop")) for f in fit_info if f.get("stop")})}


def build():
    out = {"written_by": "python -m pipeline.validation.tree_counts", **provenance.stamp(), "files": {}}
    for path in sorted(glob.glob(os.path.join(C.RESULTS, "*.json"))):
        name = os.path.basename(path)
        if name == "tree_counts.json":
            continue
        with open(path) as f:
            doc = json.load(f)
        protos = doc.get("protocols") if isinstance(doc, dict) else None
        if not isinstance(protos, dict):
            continue
        block = {}
        for pk, p in protos.items():
            for m, v in (p.get("methods") or {}).items():
                s = summarise(v.get("fit_info") or []) if isinstance(v, dict) else None
                if s:
                    block.setdefault(pk, {})[m] = s
        if block:
            out["files"][name] = block
    return out


def main(argv=None):
    out = build()
    path = analysis.write_json(out, "tree_counts.json")
    for name, block in out["files"].items():
        for pk, ms in block.items():
            for m, s in ms.items():
                print("  %-26s %-16s %-13s trees %4d / %6.0f / %4d  (min / median / max), %d of %d folds at the cap"
                      % (name, pk, m, s["min"], s["median"], s["max"], s["folds_at_the_cap"], s["folds"]))
    print("wrote", os.path.relpath(path, C.ROOT))


if __name__ == "__main__":
    sys.exit(main())
