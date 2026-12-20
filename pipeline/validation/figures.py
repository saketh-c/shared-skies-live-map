"""The two figures of the validation report, drawn from the results JSON only.

    r2_vs_distance.png                    skill against the distance to the nearest usable sensor
    sensor_correlation_vs_distance.png    how alike two sensors read, against the distance between them

Every plotted number is in docs/validation/results/ (that is the table view of
these charts). Colours are the first four slots of a validated colour-blind-safe
categorical palette, in fixed order; names sit at the line ends and in the
legend, never in colour alone.
"""
from __future__ import annotations

import json
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

from . import config as C  # noqa: E402

FIG_DIR = os.path.join(C.ROOT, "docs", "validation", "figures")
INK, INK2, GRID, AXIS, SURFACE = "#191919", "#666666", "#e7e7e7", "#c2c2c2", "#ffffff"
SLOTS = ["#257de0", "#f47230", "#00b894", "#f2a600"]
SERIES = [  # (results key or None for "the model", label)
    (None, "Model"),
    ("baseline:kriging", "Ordinary kriging of sensors"),
    ("baseline:nbr50", "Average of sensors within 50 km"),
    ("baseline:day_mean", "Statewide same-day average"),
]


MODEL_NAMES = {"rf80": "random forest, 80 trees", "rf300": "random forest, 300 trees",
               "lgbm": "LightGBM", "lgbm_l2": "LightGBM, squared error", "cat": "CatBoost",
               "blend4": "blend of four models"}
TABLE_NAMES = {"v4": "repaired training table", "production": "production training table"}


def _style(ax):
    ax.set_facecolor(SURFACE)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(AXIS)
    ax.spines["bottom"].set_linewidth(1.0)
    ax.grid(axis="y", color=GRID, linewidth=1.0, linestyle="-")
    ax.set_axisbelow(True)
    ax.tick_params(colors=INK2, length=0, labelsize=10)


def _png_meta(source, doc):
    """Text chunks stored in the PNG: the results file it was drawn from and that file's provenance."""
    m = doc.get("meta") or {}
    return {"Software": "python -m pipeline.validation.cli figures",
            "Source": "docs/validation/results/%s (git_commit_at_run %s, uncommitted_source_files_at_run %s)"
                      % (source, m.get("git_commit_at_run"), m.get("uncommitted_source_files_at_run"))}


def _titles(fig, title, subtitle):
    fig.text(0.07, 0.955, title, fontsize=14, color=INK, fontweight="semibold", ha="left", va="top")
    fig.text(0.07, 0.895, subtitle, fontsize=9.5, color=INK2, ha="left", va="top")


def _end_labels(ax, items, x_end, x_text, min_gap):
    """Names at the line ends; pushed apart with a hairline leader when they would collide."""
    items = sorted(items, key=lambda t: t[0])
    ys = [t[0] for t in items]
    for i in range(1, len(ys)):
        ys[i] = max(ys[i], ys[i - 1] + min_gap)
    for (y0, text), y in zip(items, ys):
        if abs(y - y0) > 1e-9:
            ax.plot([x_end, x_text], [y0, y], color=AXIS, linewidth=0.8, clip_on=False, zorder=1)
        ax.text(x_text, y, " " + text, color=INK, fontsize=9.5, va="center", ha="left", clip_on=False)


def distance_curve(results, dataset="v4", model=None, suffix=""):
    with open(os.path.join(C.RESULTS, results + ".json")) as f:
        doc = json.load(f)
    P = doc["protocols"]
    names = ["block_b%d%s" % (b, suffix) for b in C.BUFFERS_KM]
    if not all(n in P for n in names):
        return None
    model = model or P[names[0]].get("paired_vs") or next(k for k in P[names[0]]["methods"] if not k.startswith("baseline"))
    plt.rcParams["font.family"] = ["Helvetica Neue", "Arial", "DejaVu Sans"]
    fig, ax = plt.subplots(figsize=(8.6, 5.0), dpi=200)
    fig.patch.set_facecolor(SURFACE)
    fig.subplots_adjust(left=0.07, right=0.70, top=0.80, bottom=0.13)
    _style(ax)
    ax.set_xscale("function", functions=(np.sqrt, np.square))
    x = np.array(C.BUFFERS_KM, float)
    ends = []
    for color, (key, label) in zip(SLOTS, SERIES):
        k = key or model
        if k not in P[names[0]]["methods"]:
            continue
        r2 = np.array([P[n]["methods"][k]["r2"] for n in names])
        if key is None:
            ci = np.array([P[n]["methods"][k].get("ci95", {}).get("r2") or [np.nan, np.nan] for n in names])
            ax.fill_between(x, ci[:, 0], ci[:, 1], color=color, alpha=0.10, linewidth=0)
        ax.plot(x, r2, color=color, linewidth=2.0, solid_capstyle="round", solid_joinstyle="round",
                marker="o", markersize=6.5, markeredgecolor=SURFACE, markeredgewidth=1.5,
                label=label, zorder=3 if key is None else 2)
        ends.append((float(r2[-1]), "%s  %.2f" % (label, r2[-1])))
    if not suffix and "loso10" in P and model in P["loso10"]["methods"]:
        v = P["loso10"]["methods"][model]["r2"]
        ax.plot([0], [v], marker="o", markersize=8, markerfacecolor=SURFACE, markeredgecolor=INK2,
                markeredgewidth=1.5, linestyle="none", zorder=4)
        ax.annotate("Published style: random sensors held out,\nneighbours a few km away kept  %.2f" % v,
                    xy=(0, v), xytext=(13, v + 0.075), fontsize=9, color=INK2, va="center",
                    arrowprops=dict(arrowstyle="-", color=AXIS, linewidth=0.8))
    lo = min(0.0, np.floor(min(e[0] for e in ends) * 10) / 10)
    ax.set_ylim(lo, 0.9)
    ax.set_xlim(0, 150)
    ax.set_xticks(x)
    ax.set_xticklabels(["%d" % b for b in x])
    ax.set_xlabel("No sensor closer than this to the place being predicted (km)", color=INK2, fontsize=10)
    ax.set_ylabel("R² on held-out sensors", color=INK2, fontsize=10)
    _end_labels(ax, ends, 150, 162, 0.045 * (0.9 - lo) / 0.9)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.17), ncol=2, frameon=False, fontsize=9,
              labelcolor=INK2, handlelength=1.6, columnspacing=2.0)
    fig.subplots_adjust(bottom=0.24)
    n = P[names[0]]["methods"][model]
    when = "trained through %d, tested after" % C.TRAIN_LAST_YEAR if suffix else "all years"
    _titles(fig, "Skill falls as the nearest sensor gets farther away",
            "%s sensor-days at %s held-out Texas sensors (%s). Whole regions held out; shading is the\n"
            "95%% interval from resampling sensors. Model: %s, %s." %
            (format(n["n_rows"], ","), format(n["n_sites"], ","), when, MODEL_NAMES.get(model, model),
             TABLE_NAMES.get(dataset, dataset + " table")))
    os.makedirs(FIG_DIR, exist_ok=True)
    out = os.path.join(FIG_DIR, "r2_vs_distance%s.png" % suffix)
    fig.savefig(out, facecolor=SURFACE, metadata=_png_meta(results + ".json", doc))
    plt.close(fig)
    return out


def correlation_curve(dataset="v4"):
    p = os.path.join(C.RESULTS, "sensor_correlation_%s.json" % dataset)
    if not os.path.exists(p):
        return None
    with open(p) as f:
        doc = json.load(f)
    bins = [b for b in doc["bins"] if b["pairs"] >= 10]
    x = np.array([b["median_km"] for b in bins])
    y = np.array([b["median_r"] for b in bins])
    lo = np.array([b["p25_r"] for b in bins])
    hi = np.array([b["p75_r"] for b in bins])
    plt.rcParams["font.family"] = ["Helvetica Neue", "Arial", "DejaVu Sans"]
    fig, ax = plt.subplots(figsize=(8.6, 4.8), dpi=200)
    fig.patch.set_facecolor(SURFACE)
    fig.subplots_adjust(left=0.07, right=0.95, top=0.80, bottom=0.14)
    _style(ax)
    ax.set_xscale("function", functions=(np.sqrt, np.square))
    ax.fill_between(x, lo, hi, color=SLOTS[0], alpha=0.10, linewidth=0)
    ax.plot(x, y, color=SLOTS[0], linewidth=2.0, marker="o", markersize=6.5, markeredgecolor=SURFACE,
            markeredgewidth=1.5, solid_capstyle="round", solid_joinstyle="round")
    for b, xi, yi in zip(bins, x, y):
        if (b["km_from"], b["km_to"]) in ((2, 5), (25, 50), (100, 150), (300, 500)):
            ax.annotate("%.2f at %d to %d km" % (yi, b["km_from"], b["km_to"]), xy=(xi, yi), xytext=(8, 10),
                        textcoords="offset points", fontsize=9.5, color=INK)
    ticks = [0, 5, 10, 25, 50, 100, 150, 200, 300, 500]
    if float(x.max()) > 650:
        ticks.append(int(round(float(x.max()) / 50.0)) * 50)      # the last bin has no upper edge
    ax.set_xticks(ticks)
    ax.set_xticklabels([str(t) for t in ticks])
    ax.set_xlim(0, max(500, float(x.max()) * 1.05))
    ax.set_ylim(0, 1)
    ax.set_xlabel("Distance between the two sensors (km)", color=INK2, fontsize=10)
    ax.set_ylabel("Correlation of daily PM2.5", color=INK2, fontsize=10)
    _titles(fig, "Sensors far apart still read alike",
            "Median correlation between two Texas sensors' daily PM2.5 (%s pairs with at least %d days in common,\n"
            "%s). Shading: middle half of the pairs at that distance." %
            (format(doc["pairs"], ","), doc["min_common_days"], TABLE_NAMES.get(dataset, dataset + " table")))
    os.makedirs(FIG_DIR, exist_ok=True)
    out = os.path.join(FIG_DIR, "sensor_correlation_vs_distance.png")
    fig.savefig(out, facecolor=SURFACE, metadata=_png_meta("sensor_correlation_%s.json" % dataset, doc))
    plt.close(fig)
    return out


def make_all(results, dataset="v4", model=None):
    out = [distance_curve(results, dataset, model), distance_curve(results, dataset, model, "_year"),
           correlation_curve(dataset)]
    return [p for p in out if p]
