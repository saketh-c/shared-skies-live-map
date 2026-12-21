"""Why the re-run moved kriging in the protocols that hold out 2025 on.

The audit_reproduction.json committed before the re-run was written by harness
code older than its first commit (0595eb7). Its kriging scores differ from the
re-run's only where a protocol holds out a period. This refits kriging on the
production table both ways, the variogram fitted on the fold's training days
(the committed code) and on every day including the held-out ones, and puts
both next to the old and new files' scores. It does the same for the EPA
monitor block of d3_v3_nolegacy.json (monitor code older than d5d3ae5), where
the committed code fits the variogram on the training years. Writes nothing to
the prediction cache or the results folder.

    python docs/validation/logs/regen/variogram_days_check.py BEFORE_COMMIT
"""
import json
import os
import subprocess
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
sys.path.insert(0, ROOT)
from pipeline.validation import baselines, datasets, metrics, protocols, provenance  # noqa: E402
from pipeline.validation.features import assemble  # noqa: E402

PATH = "docs/validation/results/audit_reproduction.json"
D3 = "docs/validation/results/d3_v3_nolegacy.json"


def _git_json(before, path):
    return json.loads(subprocess.run(["git", "-C", ROOT, "show", "%s:%s" % (before, path)],
                                     capture_output=True, text=True, check=True).stdout)


def monitor_block(before):
    """Kriging at EPA monitors on v3_nolegacy, variogram fitted on 2024 and
    earlier (the committed code) and on every day."""
    from pipeline.validation import config as C, monitors
    old, new = _git_json(before, D3), json.load(open(os.path.join(ROOT, D3)))
    ds, frame = datasets.get_with_frame("v3_nolegacy")
    mon = monitors.Monitors(ds, frame, pool="all")
    out = {}
    for b in monitors.MON_BUFFERS:
        tr = monitors.train_rows(ds, C.TRAIN_LAST_YEAR)
        _, nb_tr = assemble(ds, tr, ds.pool_ok, b)
        _, nb = mon.inputs(ds, b, nb_tr["grand"])
        ok = monitors.usable_at(mon.D, mon.pool, b)
        r = {}
        for label, days in (("training_years", np.where(ds.days.year <= C.TRAIN_LAST_YEAR)[0]), ("every_day", None)):
            params = baselines.fit_variogram(ds, ds.target_ok, days)
            e, good = baselines.kriging_at(mon.pv, mon.D, ok, mon.r, mon.q, params)
            sc, _ = monitors.score(mon, np.where(good, e, nb["day_mean"]), n_boot=0)
            r["kriging_raw_rmse_variogram_on_" + label] = sc["raw"]["rmse"]
        key = str(b)
        r["old_file_kriging_raw_rmse"] = old["protocols"]["epa_monitors"]["buffers"][key]["methods"]["baseline:kriging"]["raw"]["rmse"]
        r["new_file_kriging_raw_rmse"] = new["protocols"]["epa_monitors"]["buffers"][key]["methods"]["baseline:kriging"]["raw"]["rmse"]
        out[key] = r
        print("monitors", b, r, flush=True)
    return out


def main(before):
    old = _git_json(before, PATH)
    new = json.load(open(os.path.join(ROOT, PATH)))
    ds = datasets.get("production")
    out = {"written_by": "python docs/validation/logs/regen/variogram_days_check.py", **provenance.stamp(),
           "old_file": "%s at %s" % (PATH, before), "new_file": PATH, "protocols": {}}
    for proto in ("year", "block_b50_year", "block_b100_year", "block_b50"):
        preds = {"training_days": np.full(ds.n, np.nan), "every_day": np.full(ds.n, np.nan)}
        day_full = np.full(ds.n, np.nan)
        for fold in protocols.build(ds, proto, seed=0):
            tr, te = protocols.fold_rows(ds, fold)
            if not len(tr) or not len(te):
                continue
            Xtr, nb_tr = assemble(ds, tr, fold.train_pool, fold.b)
            Xte, nb_te = assemble(ds, te, fold.test_pool, fold.b, grand=nb_tr["grand"])
            day_full[te] = nb_te["day_mean"]
            for label, days in (("training_days", np.unique(ds.di[tr])), ("every_day", None)):
                params = baselines.fit_variogram(ds, fold.train_sensors, days)
                e, okm = baselines.kriging(ds, te, fold.test_pool, fold.b, params)
                preds[label][te] = np.where(okm, e, nb_te["day_mean"])
        r = {}
        for label, p in preds.items():
            ok = np.isfinite(p)
            r["kriging_r2_variogram_on_" + label] = metrics.summarize(
                metrics.site_sums(ds.y[ok], p[ok], ds.si[ok], day_full[ok], ds.S), 0, 0)["r2"]
        r["old_file_kriging_r2"] = old["protocols"][proto]["methods"]["baseline:kriging"]["r2"]
        r["new_file_kriging_r2"] = new["protocols"][proto]["methods"]["baseline:kriging"]["r2"]
        out["protocols"][proto] = r
        print(proto, r, flush=True)
    out["d3_v3_nolegacy_epa_monitors"] = {"old_file": "%s at %s" % (D3, before), "new_file": D3,
                                          "buffers_km": monitor_block(before)}
    with open(os.path.join(HERE, "variogram_days_check.json"), "w") as f:
        json.dump(out, f, indent=1)
        f.write("\n")


if __name__ == "__main__":
    main(sys.argv[1])
