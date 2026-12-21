"""Evaluate the forecast and the alert rules on the test period (spec 1.8, 1.9).

    python -m alerts.evaluate

Reads alerts/data/panel.npz, alerts/data/table.parquet and the saved models.
Writes alerts/eval/evaluation.json, the charts (reliability.png, shap_top5.png,
results.png), alerts/replay/<event_id>.json (up to 3 replays), and
alerts/eval/message_cases.json (real test-period cases for the message test).

Methods simulated hour by hour on the test period, with a 6-hour cooldown per
sensor (definitions in alerts/events.py):
  1. ours: calibrated probability >= threshold, OR the NowCast at this sensor
     or at any sensor within 1.5 km is already >= 35.5 (sensor-first rule)
  2. forecast alone: calibrated probability >= threshold
  3. current reading only: this sensor's NowCast >= 35.5
  5. regressor (optional): predicted max NowCast over the next 3 hours >= 35.5
(Method 4, the nearest official monitor, is not run; see DIFFERENCES_FROM_SPEC.md.)
A prediction exists only where the sensor is fresh (latest valid hour at most
2 hours old), as in live use.
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from . import config as C
from . import events as E
from . import features as F
from .aqi import aqi as aqi_index, category
from .dataset import TABLE, load_panel, split_of

METHODS = ("ours", "forecast", "current", "regressor")
METHOD_LABELS = {"ours": "Forecast + sensor-first (ours)", "forecast": "Forecast alone",
                 "current": "Current reading only", "regressor": "Exact-value regressor"}
SIM_WARMUP_H = 12
WEST_SOUTH_DALLAS_ZIPS = {"75212", "75211", "75208", "75203", "75224", "75232", "75233", "75236", "75237",
                          "75241", "75249", "75216", "75215", "75210", "75217", "75227", "75253"}


# ── Model loading and prediction ─────────────────────────────────────────────
def load_models(models_dir: Path = C.MODELS) -> dict:
    import joblib
    import lightgbm as lgb
    meta = json.loads((models_dir / "forecast_v1_meta.json").read_text())
    out = {"meta": meta, "booster": lgb.Booster(model_file=str(models_dir / "forecast_v1.txt")),
           "calibrator": joblib.load(models_dir / "forecast_v1_calibrator.joblib")}
    reg = models_dir / "forecast_v1_regressor.txt"
    out["regressor"] = lgb.Booster(model_file=str(reg)) if reg.exists() else None
    return out


def predict(models: dict, X: pd.DataFrame) -> tuple[np.ndarray, np.ndarray | None]:
    feats = models["meta"]["features"]
    raw = models["booster"].predict(X[feats])
    prob = models["calibrator"].predict(raw)
    reg = models["regressor"].predict(X[feats]) if models["regressor"] is not None else None
    return prob, reg


def to_wide(values: np.ndarray, rows: np.ndarray, cols: np.ndarray, shape) -> np.ndarray:
    out = np.full(shape, np.nan)
    out[rows, cols] = values
    return out


# ── Simulation ───────────────────────────────────────────────────────────────
def near_lists(lat, lon, km: float) -> list[np.ndarray]:
    d, _ = F.neighbor_geometry(lat, lon)
    return [np.flatnonzero(d[s] <= km) for s in range(len(lat))]


def triggers(nc: np.ndarray, prob: np.ndarray, reg: np.ndarray | None, thr: float, near15) -> dict:
    hi = np.where(np.isfinite(nc), nc >= C.LEVEL1, False)
    nearby = np.zeros_like(hi)
    for s, nb in enumerate(near15):
        if nb.size:
            nearby[:, s] = hi[:, nb].any(axis=1)
    fc = np.where(np.isfinite(prob), prob >= thr, False)
    out = {"ours": fc | hi | nearby, "forecast": fc, "current": hi,
           "_here": hi, "_nearby": nearby, "_fc": fc}
    if reg is not None:
        out["regressor"] = np.where(np.isfinite(reg), reg >= C.LEVEL1, False)
    return out


def run_simulation(P: dict, trig: dict, t_lo: int, sim_lo: int, sensors: np.ndarray, held: set,
                   methods=METHODS) -> dict:
    """Per method: pooled event and alert records (with day, sensor, group flags)
    and the alert rows per sensor (for replays and message cases)."""
    T = len(P["times"])
    local_days = pd.DatetimeIndex(P["times"]).tz_convert(C.LOCAL_TZ).strftime("%Y-%m-%d").to_numpy()
    ev_by_sensor = {s: E.find_events(P["nowcast"][:, s]) for s in sensors}
    out = {}
    for m in methods:
        if m not in trig:
            continue
        evs, als, alert_rows = [], [], {}
        for s in sensors:
            tr = trig[m][:, s].copy()
            tr[:sim_lo] = False
            fired = E.simulate(tr)
            alert_rows[s] = fired
            sc = E.score_sensor(ev_by_sensor[s], fired, t_lo=t_lo, t_hi=T, n_rows=T)
            sid = int(P["ids"][s])
            flags = {"sensor": sid, "held_out": sid in held, "dallas": P["county"][s] == C.OPERATING_COUNTY}
            for e in sc["events"]:
                evs.append({**e, **flags, "day": local_days[e["onset"]], "col": int(s)})
            for a in sc["alerts"]:
                als.append({**a, **flags, "day": local_days[a["t"]], "col": int(s)})
        out[m] = {"events": evs, "alerts": als, "alert_rows": alert_rows}
    out["_events_by_sensor"] = ev_by_sensor
    return out


def group_report(sim: dict, keep, methods=METHODS, n_boot: int = 2000) -> dict:
    rep = {}
    for m in methods:
        if m not in sim:
            continue
        ev = [e for e in sim[m]["events"] if keep(e)]
        al = [a for a in sim[m]["alerts"] if keep(a)]
        s = E.summarise(ev, al)
        s["ci95"] = E.bootstrap(ev, al, n=n_boot)
        s["sensors_with_events"] = len({e["sensor"] for e in ev})
        s["event_days"] = len({e["day"] for e in ev})
        rep[m] = s
    return rep


# ── Calibration, SHAP ────────────────────────────────────────────────────────
def calibration(prob: np.ndarray, y: np.ndarray, path: Path) -> dict:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from sklearn.metrics import brier_score_loss
    band = (prob >= 0.6) & (prob <= 0.8)
    edges = np.linspace(0, 1, 11)
    idx = np.clip(np.digitize(prob, edges[1:-1]), 0, 9)
    bins = []
    for b in range(10):
        m = idx == b
        bins.append({"bin": [float(edges[b]), float(edges[b + 1])], "rows": int(m.sum()),
                     "mean_prob": float(prob[m].mean()) if m.any() else None,
                     "observed_rate": float(y[m].mean()) if m.any() else None})
    fig, ax = plt.subplots(figsize=(6, 6), dpi=150)
    ax.plot([0, 1], [0, 1], ls="--", color="#888", lw=1, label="Perfect calibration")
    pts = [(b["mean_prob"], b["observed_rate"], b["rows"]) for b in bins if b["rows"] >= 20]
    if pts:
        ax.plot([p[0] for p in pts], [p[1] for p in pts], marker="o", color="#c05621", lw=2, label="Test period")
    ax.set_xlabel("Forecast chance of orange air in the next 3 hours", fontsize=12)
    ax.set_ylabel("How often orange air followed", fontsize=12)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.set_title("Reliability (bins with at least 20 hours)", fontsize=13)
    ax.legend(loc="upper left")
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return {"rows": int(len(y)), "brier": float(brier_score_loss(y, prob)),
            "band_0_6_to_0_8": {"rows": int(band.sum()),
                                "observed_rate": float(y[band].mean()) if band.any() else None},
            "bins": bins}


def shap_top(booster, X: pd.DataFrame, path: Path, n_max: int = 20000) -> dict:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import shap
    import warnings
    if len(X) > n_max:
        X = X.sample(n=n_max, random_state=C.SEED)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=UserWarning)     # shap's note that binary output is a list
        sv = shap.TreeExplainer(booster).shap_values(X)
    if isinstance(sv, list):
        sv = sv[-1]
    sv = np.asarray(sv)
    if sv.ndim == 3:
        sv = sv[..., -1]
    mean_abs = np.abs(sv).mean(axis=0)
    order = np.argsort(-mean_abs)
    top = [{"feature": X.columns[i], "mean_abs_shap": float(mean_abs[i])} for i in order[:5]]
    names = [READABLE.get(t["feature"], t["feature"]) for t in top][::-1]
    fig, ax = plt.subplots(figsize=(9, 4.8), dpi=150)
    ax.barh(names, [t["mean_abs_shap"] for t in top][::-1], color="#2b6cb0")
    ax.set_xlabel("Mean |SHAP value| (log-odds)", fontsize=13)
    ax.set_title("Top 5 inputs of the forecast", fontsize=15)
    ax.tick_params(labelsize=12)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return {"rows": int(len(X)), "top5": top,
            "all": [{"feature": X.columns[i], "mean_abs_shap": float(mean_abs[i])} for i in order]}


READABLE = {
    "nowcast": "NowCast now", "pm_lag0": "PM2.5 this hour", "max_12h": "Max PM2.5, last 12 h",
    "slope_3h": "Trend, last 3 h", "slope_6h": "Trend, last 6 h", "std_6h": "Variability, last 6 h",
    "nbr2_mean": "Neighbors within 2 km (mean)", "nbr2_max": "Neighbors within 2 km (max)",
    "nbr10_mean": "Neighbors within 10 km (mean)", "nbr10_max": "Neighbors within 10 km (max)",
    "nbr10_change1h": "Neighbors within 10 km, 1-h change", "nbr2_change1h": "Neighbors within 2 km, 1-h change",
    "upwind_mean": "Upwind sensors (mean)", "fireworks": "Fireworks hours", "hour_sin": "Hour of day (sin)",
    "hour_cos": "Hour of day (cos)", "month": "Month", "day_of_week": "Day of week", "w_blh": "Boundary layer height",
    "w_wind_speed": "Wind speed", "w_temp": "Temperature", "w_rh": "Relative humidity", "w_precip": "Precipitation",
    "rh_sensor": "Sensor humidity", "nbr10_count": "Neighbors within 10 km (count)",
    "nbr2_count": "Neighbors within 2 km (count)", "w_wind_dir_sin": "Wind direction (sin)",
    "w_wind_dir_cos": "Wind direction (cos)",
}


CHART_ACCENT, CHART_MUTED = "#257de0", "#a3a3a3"            # ours; the other methods
CHART_INK, CHART_INK2, CHART_GRID = "#191919", "#666666", "#e6e6e6"


def _hbar(ax, y: float, value: float, height: float, color: str, radius_px: float = 6.0) -> None:
    """A horizontal bar from 0 to `value`: square at the baseline, a rounded data end of
    `radius_px` display pixels. Call it after the axes' limits and position are final."""
    from matplotlib.patches import FancyBboxPatch, Rectangle
    if not value or value <= 0:
        return
    inv = ax.transData.inverted()
    (x0, y0), (x1, y1) = inv.transform((0, 0)), inv.transform((1, 1))
    dx, dy = abs(x1 - x0), abs(y1 - y0)                        # data units per display pixel
    rx = min(radius_px * dx, value / 2)
    ax.add_patch(FancyBboxPatch((0, y - height / 2), value, height, boxstyle=f"round,pad=0,rounding_size={rx}",
                                mutation_aspect=dy / dx, facecolor=color, edgecolor="none", zorder=2))
    ax.add_patch(Rectangle((0, y - height / 2), value - rx, height, facecolor=color, edgecolor="none", zorder=2))


def results_chart(rep: dict, path: Path) -> None:
    """The results chart for the video: three panels side by side (hit rate with its 95% CI,
    median lead time, and the share of events warned at least 1 hour ahead), one row per
    method, our method in the accent color. Every number on it comes from `rep`."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    ms = [m for m in METHODS if m in rep and rep[m]["hit_rate"] is not None]
    n_ev = max(rep[m]["events"] for m in ms)
    a, b = (pd.Timestamp(d) for d in C.SPLITS["test"])
    span = f"{a:%B} to {b:%B %Y}" if a.year == b.year else f"{a:%B %Y} to {b:%B %Y}"
    rows = np.arange(len(ms))[::-1]                            # ours on top
    panels = [
        ("Events warned in time", f"% of the {n_ev} events", "%", [100 * rep[m]["hit_rate"] for m in ms],
         [((rep[m].get("ci95") or {}).get("hit_rate")) for m in ms], (0, 100)),
        ("Median lead time", "hours before the air turned orange", " h", [rep[m]["median_lead_h"] or 0 for m in ms],
         [None] * len(ms), (0, 3)),
        ("Warned 1 hour or more ahead", f"% of the {n_ev} events", "%",
         [100 * (rep[m].get("hits_lead_ge_1h") or 0) / rep[m]["events"] if rep[m]["events"] else 0 for m in ms],
         [None] * len(ms), (0, 100)),
    ]
    fig, axes = plt.subplots(1, 3, figsize=(16, 5.6), dpi=150, sharey=True)
    fig.subplots_adjust(left=0.2, right=0.98, top=0.8, bottom=0.17, wspace=0.12)
    fig.suptitle(f"Tested on {n_ev} unhealthy-air events, {span}", fontsize=21, color=CHART_INK, y=0.97)
    for ax, (title, unit_label, unit, vals, cis, (lo, hi)) in zip(axes, panels):
        if unit != "%":                                        # percentages never pass 100
            hi = max(hi, float(np.ceil(max(vals))))
        ax.set_xlim(lo, hi * 1.22)                             # room for the value labels
        ax.set_ylim(-0.6, len(ms) - 0.4)
        ticks = np.linspace(lo, hi, 5) if unit == "%" else np.arange(0, hi + 0.01, 1)
        ax.set_xticks(ticks)
        ax.set_xticklabels([f"{t:g}" for t in ticks])
        ax.set_title(title, fontsize=19, color=CHART_INK, pad=12)
        ax.set_xlabel(unit_label, fontsize=14, color=CHART_INK2)
        ax.tick_params(axis="x", labelsize=14, colors=CHART_INK2, length=0)
        ax.tick_params(axis="y", length=0)
        ax.grid(axis="x", color=CHART_GRID, linewidth=1, zorder=0)
        ax.set_axisbelow(True)
        for side in ("top", "right", "bottom"):
            ax.spines[side].set_visible(False)
        ax.spines["left"].set_color(CHART_INK2)
    for ax, (title, unit_label, unit, vals, cis, _) in zip(axes, panels):
        for y, m, v, c in zip(rows, ms, vals, cis):
            _hbar(ax, y, v, 0.56, CHART_ACCENT if m == "ours" else CHART_MUTED)
            end = v
            if c:
                c0, c1 = 100 * c[0], 100 * c[1]
                ax.plot([c0, c1], [y, y], color=CHART_INK2, linewidth=1.5, zorder=3, solid_capstyle="butt")
                ax.plot([c0, c0], [y - 0.12, y + 0.12], color=CHART_INK2, linewidth=1.5, zorder=3)
                ax.plot([c1, c1], [y - 0.12, y + 0.12], color=CHART_INK2, linewidth=1.5, zorder=3)
                end = max(v, c1)
            text = f"{v:.0f}%" if unit == "%" else f"{v:g} h"
            ax.text(end + (ax.get_xlim()[1] * 0.025), y, text, va="center", ha="left", fontsize=18,
                    fontweight="bold" if m == "ours" else "normal", color=CHART_INK, zorder=4)
    axes[0].set_yticks(rows)
    axes[0].set_yticklabels([CHART_LABELS[m] for m in ms], fontsize=16, color=CHART_INK)
    fig.text(0.2, 0.015, "Whiskers: 95% confidence interval (whole days resampled).", fontsize=12,
             color=CHART_INK2, ha="left", va="bottom")
    fig.savefig(path)
    plt.close(fig)


CHART_LABELS = {"ours": "Forecast + sensor-first\n(ours)", "forecast": "Forecast alone",
                "current": "Current reading only", "regressor": "Exact-value regressor"}


# ── Places (ZIP of each sensor) ──────────────────────────────────────────────
def sensor_zips(lat, lon) -> list[str | None]:
    from . import geo
    zfc = json.loads((C.GEO / "zcta_2020_dallas_box.geojson").read_text())
    return geo.assign(lat, lon, geo.shapes(zfc, "ZCTA5"))


def place_labels(z: str | None, zip_index: dict) -> tuple[str, str]:
    if z and z in zip_index["zips"]:
        return zip_index["zips"][z]["label"], zip_index["zips"][z]["label_es"]
    if z:
        return f"ZIP {z}", f"el código postal {z}"
    return "your area", "su área"


# ── Replays and message cases ────────────────────────────────────────────────
def reason_at(trig: dict, t: int, s: int) -> tuple[str | None, list[str]]:
    rs = []
    if trig["_fc"][t, s]:
        rs.append("forecast")
    if trig["_here"][t, s]:
        rs.append("sensor_first_here")
    if trig["_nearby"][t, s]:
        rs.append("sensor_first_nearby")
    primary = "sensor_first_here" if "sensor_first_here" in rs else (rs[0] if rs else None)
    return primary, rs


def export_replays(P, sim, trig, prob, thr, zips, zip_index, n: int = 3) -> list[dict]:
    T = len(P["times"])
    local = pd.DatetimeIndex(P["times"]).tz_convert(C.LOCAL_TZ)
    cands = []
    for e in sim["ours"]["events"]:
        s = e["col"]
        if not (e["dallas"] and e["hit"] and e["lead"] is not None and e["lead"] >= 1):
            continue
        if e["onset"] - 12 < 0 or e["onset"] + 6 >= T:
            continue
        z = zips[s]
        cands.append((0 if z in WEST_SOUTH_DALLAS_ZIPS else 1, -e["lead"], -e["peak"], e["onset"], s, z, e))
    cands.sort(key=lambda c: c[:4])
    chosen, used_days, used_sensors = [], set(), set()
    for c in cands:
        day = local[c[3]].strftime("%Y-%m-%d")
        if day in used_days or c[4] in used_sensors:
            continue
        chosen.append(c)
        used_days.add(day)
        used_sensors.add(c[4])
        if len(chosen) == n:
            break
    C.REPLAY.mkdir(parents=True, exist_ok=True)
    out = []
    for _, _, _, onset, s, z, e in chosen:
        sid = int(P["ids"][s])
        alert_rows = set(int(a) for a in sim["ours"]["alert_rows"][s])
        hours = []
        for off in range(-12, 7):
            t = onset + off
            nc = P["nowcast"][t, s]
            cat = category(nc) if np.isfinite(nc) else None
            fired = t in alert_rows
            primary, allr = reason_at(trig, t, s) if fired else (None, [])
            hours.append({"offset_h": off, "time_local": local[t].strftime("%Y-%m-%dT%H:%M"),
                          "time_utc": P["times"][t].strftime("%Y-%m-%dT%H:%M:%SZ"),
                          "nowcast": float(nc) if np.isfinite(nc) else None,
                          "aqi": aqi_index(nc) if np.isfinite(nc) else None,
                          "category": cat["key"] if cat else None, "color": cat["color"] if cat else None,
                          "prob": float(prob[t, s]) if np.isfinite(prob[t, s]) else None,
                          "alert": bool(fired), "reason": primary, "reasons": allr})
        first = next(h for h in hours if h["alert"] and -C.HORIZON_H <= h["offset_h"] <= 0)
        place, place_es = place_labels(z, zip_index)
        when = local[onset]
        eid = f"s{sid}_{when.strftime('%Y%m%dT%H%M')}"
        doc = {"event_id": eid,
               "title": f"{when.strftime('%B')} {when.day}, {when.year}, a sensor in {place}",
               "title_es": f"{when.day} de {MESES[when.month - 1]} de {when.year}, un sensor en {place_es}",
               "sensor_index": sid, "zip": z, "place": place, "place_es": place_es,
               "onset_local": when.strftime("%Y-%m-%dT%H:%M"),
               "onset_utc": P["times"][onset].strftime("%Y-%m-%dT%H:%M:%SZ"),
               "threshold": float(thr), "peak_nowcast": e["peak"],
               "first_alert_offset_h": first["offset_h"], "first_alert_reason": first["reason"],
               "method": METHOD_LABELS["ours"], "hours": hours,
               "written_by": "python -m alerts.evaluate"}
        (C.REPLAY / f"{eid}.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
        out.append({"event_id": eid, "sensor_index": sid, "zip": z, "place": place, "onset_local": doc["onset_local"],
                    "lead_h": e["lead"], "first_alert_reason": first["reason"], "peak_nowcast": e["peak"]})
    # The API serves every file in the folder, so a replay an earlier run wrote must not linger.
    keep = {f"{r['event_id']}.json" for r in out}
    for p in C.REPLAY.glob("*.json"):
        if p.name not in keep:
            p.unlink()
    return out


MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre")


def message_cases(P, sim, trig, prob, zips, zip_index, t_lo: int, n_target: int = 200) -> dict:
    """Real test-period cases for the 200-message test: our method's alerts
    (forecast or sensor-first, with the level the NowCast reached) and the
    improving notes that would follow them, at sensors inside the Dallas-area ZIPs.
    Each (kind, sensor, hour) is one case: when two alerts of one episode at a
    sensor lead to the same improving hour, that improving note is kept once, with
    the highest level of those alerts, and its since_local is the end of the first
    of the two clean hours, as in the live job (run_hourly.improving_due)."""
    from .templates import level_for_nowcast
    local = pd.DatetimeIndex(P["times"]).tz_convert(C.LOCAL_TZ)
    nc = P["nowcast"]
    near15 = near_lists(P["lat"], P["lon"], C.SENSOR_FIRST_KM)
    T = len(P["times"])
    cases, seen = [], {}
    rank = {"orange": 1, "red": 2, "purple": 3}

    def add(case: dict) -> None:
        key = (case["kind"], case["source"]["sensor_index"], case["source"]["time_utc"])
        old = seen.get(key)
        if old is None:
            seen[key] = case
            cases.append(case)
        elif case["kind"] == "improving" and rank[case["level"]] > rank[old["level"]]:
            old["level"] = case["level"]             # the episode's highest level, as live

    for s, rows in sim["ours"]["alert_rows"].items():
        z = zips[s]
        if not z:
            continue
        place, place_es = place_labels(z, zip_index)
        group = np.r_[s, near15[s]]
        for t in rows:
            if t < t_lo:
                continue
            primary, _ = reason_at(trig, t, s)
            ncmax = np.nanmax(nc[t, group]) if np.isfinite(nc[t, group]).any() else np.nan
            if primary == "forecast" and not (np.isfinite(ncmax) and ncmax >= C.LEVEL1):
                kind, level = "forecast", "orange"
            else:
                kind, level = "sensor_first", level_for_nowcast(ncmax) or "orange"
            recent = [None if not np.isfinite(v) else float(v) for v in nc[max(0, t - 3):t + 1, s]]
            src = {"sensor_index": int(P["ids"][s]), "time_utc": P["times"][t].strftime("%Y-%m-%dT%H:%M:%SZ")}
            add({"zip": z, "place": place, "place_es": place_es, "level": level, "kind": kind,
                 "prob": float(prob[t, s]) if np.isfinite(prob[t, s]) else None,
                 "nowcast_recent": recent, "since_local": None, "source": src})
            # the improving note: first hour after the alert when the group has stayed below 35.5 for 2 straight hours
            below = 0
            for u in range(t + 1, min(T, t + 72)):
                v = nc[u, group]
                if np.isfinite(v).any() and np.nanmax(v) < C.LEVEL1:
                    below += 1
                else:
                    below = 0
                if below == C.IMPROVING_H:
                    since = u - C.IMPROVING_H + 1         # the first clean hour; live states its end
                    rec = [None if not np.isfinite(x) else float(x) for x in nc[max(0, u - 3):u + 1, s]]
                    add({"zip": z, "place": place, "place_es": place_es, "level": level,
                         "kind": "improving", "prob": None, "nowcast_recent": rec,
                         "since_local": (local[since] + pd.Timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
                         "source": {"sensor_index": int(P["ids"][s]),
                                    "time_utc": P["times"][u].strftime("%Y-%m-%dT%H:%M:%SZ")}})
                    break
    counts = Counter((c["kind"], c["level"]) for c in cases)
    doc = {"written_by": "python -m alerts.evaluate", "cases": cases, "unique_cases": len(seen),
           "by_kind_level": {f"{k}/{l}": n for (k, l), n in sorted(counts.items())},
           "note": "every case is a real test-period alert (or the improving note after it) of our method at a "
                   "sensor inside a Dallas-area ZIP; the message test draws its 200 from these"}
    (C.EVAL / "message_cases.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    return {k: v for k, v in doc.items() if k != "cases"}


# ── Fairness ─────────────────────────────────────────────────────────────────
def fairness(P, sim, sensors: np.ndarray, n_boot: int = 2000) -> dict:
    from . import income
    inc = income.tract_incomes()
    tracts = income.sensor_tracts(P["lat"][sensors], P["lon"][sensors])
    rows = []
    for s, tr in zip(sensors, tracts):
        rows.append({"col": int(s), "sensor": int(P["ids"][s]), "tract": tr, "income": inc.get(tr) if tr else None})
    with_inc = [r for r in rows if r["income"] is not None]
    med = float(np.median([r["income"] for r in with_inc])) if with_inc else None
    low = {r["sensor"] for r in with_inc if r["income"] < med}
    high = {r["sensor"] for r in with_inc if r["income"] >= med}
    out = {"source": "2020 Census tracts (TIGERweb) and " + income.ACS_LABEL,
           "test_sensors": len(rows), "sensors_with_income": len(with_inc), "median_income": med,
           "split_rule": "lower half: tract income below the median; upper half: at or above it"}
    for name, group in (("lower_income_half", low), ("upper_income_half", high)):
        rep = group_report(sim, lambda r, g=group: r["sensor"] in g, methods=("ours",), n_boot=n_boot)["ours"]
        # "sensors" is the size of the half; rep's "sensors_with_events" is how many of them had a
        # test-period event (the report gives both, as "<events> events at <with events> of its <size> sensors")
        out[name] = {"sensors": len(group), **rep}
    return out


# ── Main ─────────────────────────────────────────────────────────────────────
def run(P: dict, table: pd.DataFrame, models: dict, n_boot: int = 2000, do_shap: bool = True,
        do_fairness: bool = True, eval_dir: Path = C.EVAL) -> dict:
    eval_dir.mkdir(parents=True, exist_ok=True)
    thr = float(models["meta"]["threshold"])
    times = pd.DatetimeIndex(P["times"])
    T, S = P["pm"].shape
    local_dates = times.tz_convert(C.LOCAL_TZ).date
    split = split_of(local_dates)
    t_lo = int(np.flatnonzero(split == "test")[0])
    sim_lo = max(0, t_lo - SIM_WARMUP_H)
    # predictions for every fresh row from the warm-up start to the end
    sub = table[pd.DatetimeIndex(table["time_utc"]) >= times[sim_lo]]
    prob_v, reg_v = predict(models, sub)
    r_idx = pd.Index(times).get_indexer(pd.DatetimeIndex(sub["time_utc"]))
    c_idx = pd.Index(P["ids"]).get_indexer(sub["sensor_index"])
    prob = to_wide(prob_v, r_idx, c_idx, (T, S))
    reg = to_wide(reg_v, r_idx, c_idx, (T, S)) if reg_v is not None else None
    test_rows = sub["split"].to_numpy() == "test"
    lab = test_rows & sub["y1"].notna().to_numpy()
    y = sub["y1"].to_numpy()[lab].astype(int)
    p_lab = prob_v[lab]
    held = set(int(x) for x in table.loc[table["held_out"], "sensor_index"].unique())
    held_lab = lab & sub["held_out"].to_numpy()

    res = {"written_by": "python -m alerts.evaluate",
           "written_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "threshold": thr, "test_dates_local": list(C.SPLITS["test"])}
    res["accuracy_trap"] = {"labeled_test_hours": int(lab.sum()), "label0_hours": int((y == 0).sum()),
                            "never_alert_accuracy": float((y == 0).mean()) if len(y) else None,
                            "held_out_labeled_hours": int(held_lab.sum()),
                            "held_out_never_alert_accuracy":
                                float((sub["y1"].to_numpy()[held_lab] == 0).mean()) if held_lab.any() else None}
    res["calibration"] = calibration(p_lab, y, eval_dir / "reliability.png")
    from sklearn.metrics import average_precision_score
    res["test_ap"] = float(average_precision_score(y, p_lab)) if y.any() else None
    res["test_row_level_at_threshold"] = {
        "alerts": int((p_lab >= thr).sum()),
        "precision": float(y[p_lab >= thr].mean()) if (p_lab >= thr).any() else None,
        "recall": float((p_lab[y == 1] >= thr).mean()) if y.any() else None}
    if do_shap:
        res["shap"] = shap_top(models["booster"], sub.loc[lab, models["meta"]["features"]],
                               eval_dir / "shap_top5.png")

    near15 = near_lists(P["lat"], P["lon"], C.SENSOR_FIRST_KM)
    trig = triggers(P["nowcast"], prob, reg, thr, near15)
    has_test = np.isfinite(P["nowcast"][t_lo:]).any(axis=0)
    sensors = np.flatnonzero(has_test)
    sim = run_simulation(P, trig, t_lo, sim_lo, sensors, held)
    res["test_sensors"] = int(len(sensors))
    res["test_sensors_held_out"] = int(sum(1 for s in sensors if int(P["ids"][s]) in held))
    res["test_sensors_dallas"] = int(sum(1 for s in sensors if P["county"][s] == C.OPERATING_COUNTY))
    res["sensor_first_pairs_within_1_5_km"] = int(sum(len(n) for n in near15) // 2)
    res["all_test_sensors"] = group_report(sim, lambda r: True, n_boot=n_boot)
    res["held_out_sensors"] = group_report(sim, lambda r: r["held_out"], n_boot=n_boot)
    res["dallas_county_sensors"] = group_report(sim, lambda r: r["dallas"], n_boot=n_boot)
    # level 2: sensor-first rule only (unless a level-2 model exists; see training.json)
    t2 = np.where(np.isfinite(P["nowcast"]), P["nowcast"] >= C.LEVEL2, False)
    near2 = np.zeros_like(t2)
    for s, nb in enumerate(near15):
        if nb.size:
            near2[:, s] = t2[:, nb].any(axis=1)
    ev2, al2 = [], []
    local_days = times.tz_convert(C.LOCAL_TZ).strftime("%Y-%m-%d").to_numpy()
    for s in sensors:
        tr = (t2[:, s] | near2[:, s]).copy()
        tr[:sim_lo] = False
        sc = E.score_sensor(E.find_events(P["nowcast"][:, s], C.LEVEL2), E.simulate(tr), t_lo=t_lo, t_hi=T, n_rows=T)
        ev2 += [{**e, "day": local_days[e["onset"]]} for e in sc["events"]]
        al2 += [{**a, "day": local_days[a["t"]]} for a in sc["alerts"]]
    res["level2_sensor_first"] = {**E.summarise(ev2, al2), "ci95": E.bootstrap(ev2, al2, n=n_boot)}
    if do_fairness:
        res["fairness"] = fairness(P, sim, sensors, n_boot=n_boot)
    results_chart(res["all_test_sensors"], eval_dir / "results.png")
    zip_index = json.loads((C.STATIC / "zip_index.json").read_text())
    zips = sensor_zips(P["lat"], P["lon"])
    res["replays"] = export_replays(P, sim, trig, prob, thr, zips, zip_index)
    res["message_cases"] = message_cases(P, sim, trig, prob, zips, zip_index, t_lo)
    (eval_dir / "evaluation.json").write_text(json.dumps(res, indent=1, default=float) + "\n")
    return res


def main():
    P = load_panel()
    table = pd.read_parquet(TABLE)
    res = run(P, table, load_models())
    show = {k: res[k] for k in ("threshold", "accuracy_trap", "test_sensors", "test_sensors_held_out")}
    show["ours_all"] = {k: v for k, v in res["all_test_sensors"]["ours"].items() if k != "ci95"}
    print(json.dumps(show, indent=1, default=float))


if __name__ == "__main__":
    main()
