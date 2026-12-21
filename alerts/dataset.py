"""Build the hourly panel and the training table (spec 1.2 to 1.6).

    python -m alerts.dataset

Reads only cached responses (no downloads): the PurpleAir hourly history in
alerts/data/raw/history/ and the Open-Meteo archive in alerts/data/raw/weather/.
Writes (all gitignored except the summary):
  alerts/data/panel.npz           wide hourly arrays (hours x sensors): raw A, B and
                                  humidity, corrected PM2.5, NowCast, the RH used
  alerts/data/table.parquet       one row per (hour, sensor) where the sensor is fresh
                                  (its latest valid hour at most 2 hours old): the
                                  features, the labels, the split and the held-out flag
  alerts/eval/dataset_summary.json  the counts the report quotes

Splits are by local (America/Chicago) date of hour t. Rows whose 3-hour label
window crosses into the next split are marked `embargo` and never used to fit,
calibrate or pick the threshold. Held-out sensors: 20% of the sensors, chosen
with seed 42, never training targets (they still serve as neighbors).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from . import config as C
from . import features as F
from . import weather as W
from .sensors import local_midnight_utc

PANEL = C.DATA / "panel.npz"
TABLE = C.DATA / "table.parquet"
SUMMARY = C.EVAL / "dataset_summary.json"


# ── Reading the cached history ───────────────────────────────────────────────
def read_history(sensor_index: int) -> pd.DataFrame:
    """Every cached history response of one sensor -> DataFrame(time_s, a, b, humidity),
    one row per hour (duplicates across windows dropped)."""
    folder = C.RAW / "history" / str(int(sensor_index))
    frames = []
    for p in sorted(folder.glob("*.json")) if folder.exists() else []:
        payload = json.loads(p.read_text())
        rows = payload.get("data") or []
        if not rows:
            continue
        df = pd.DataFrame(rows, columns=payload["fields"])
        frames.append(df.rename(columns={"time_stamp": "time_s", "pm2.5_cf_1_a": "a",
                                         "pm2.5_cf_1_b": "b"})[["time_s", "a", "b", "humidity"]])
    if not frames:
        return pd.DataFrame(columns=["time_s", "a", "b", "humidity"])
    df = pd.concat(frames, ignore_index=True)
    df["time_s"] = pd.to_numeric(df["time_s"]).astype(np.int64)
    for c in ("a", "b", "humidity"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df.drop_duplicates("time_s", keep="last").sort_values("time_s", ignore_index=True)


def hour_grid() -> pd.DatetimeIndex:
    """Every UTC hour from local 2024-01-01 00:00 to local 2026-11-30 23:00."""
    t0 = local_midnight_utc(C.HISTORY_START)
    end_day = (pd.Timestamp(C.HISTORY_END) + pd.Timedelta(days=1)).date().isoformat()
    t1 = local_midnight_utc(end_day)
    return pd.date_range(pd.Timestamp(t0, unit="s", tz="UTC"), pd.Timestamp(t1, unit="s", tz="UTC"),
                         freq="h", inclusive="left")


def split_of(local_dates: pd.Series | pd.Index) -> np.ndarray:
    d = pd.Index(local_dates).astype(str)
    out = np.full(len(d), "", dtype=object)
    for name, (a, b) in C.SPLITS.items():
        out[(d >= a) & (d <= b)] = name
    return out


def held_out_sensors(sensor_ids) -> list[int]:
    ids = np.array(sorted(int(s) for s in sensor_ids))
    n = int(round(C.HELD_OUT_SHARE * len(ids)))
    rng = np.random.default_rng(C.SEED)
    return sorted(int(x) for x in rng.choice(ids, size=n, replace=False))


# ── Building ─────────────────────────────────────────────────────────────────
def build_panel() -> dict:
    plan = json.loads((C.DATA / "history_plan.json").read_text())
    sens = {s["sensor_index"]: s for s in json.loads((C.STATIC / "sensors.json").read_text())["sensors"]}
    times = hour_grid()
    t_s = (times.asi8 // 10**9).astype(np.int64)
    pos = {int(t): i for i, t in enumerate(t_s)}
    ids, a_cols, b_cols, h_cols, off_grid = [], [], [], [], 0
    for p in plan:
        sid = int(p["sensor_index"])
        df = read_history(sid)
        if df.empty:
            continue
        off_grid += int((df["time_s"] % 3600 != 0).sum())
        df["time_s"] = df["time_s"] - df["time_s"] % 3600
        df = df.drop_duplicates("time_s", keep="last")
        rows = df["time_s"].map(pos)
        df = df[rows.notna()]
        rows = rows[rows.notna()].astype(int).to_numpy()
        a = np.full(len(times), np.nan); b = a.copy(); h = a.copy()
        a[rows], b[rows], h[rows] = df["a"].to_numpy(), df["b"].to_numpy(), df["humidity"].to_numpy()
        ids.append(sid); a_cols.append(a); b_cols.append(b); h_cols.append(h)
    a, b, hum = (np.column_stack(c) if c else np.empty((len(times), 0)) for c in (a_cols, b_cols, h_cols))
    lat = np.array([sens[i]["lat"] for i in ids]); lon = np.array([sens[i]["lon"] for i in ids])
    cells = [W.cell_key(W.cell_of(la, lo)) for la, lo in zip(lat, lon)]
    cell_frames = {}
    for ck in sorted(set(cells)):
        ix = tuple(int(v) for v in ck.split("_"))
        cell_frames[ck] = W.archive_cell(ix, W.TRAINING_START_UTC, W.TRAINING_END_UTC)
    wx = F.weather_wide(times, cell_frames, cells)
    # The correction's RH fallback is Open-Meteo RH during the same hour (end-of-hour stamp).
    cc = F.clean_and_correct(a, b, hum, wx["w_rh"])
    pm = cc["pm"]
    nowcast = F.nowcast_wide(pm)
    return {"times": times, "ids": np.array(ids, dtype=np.int64), "lat": lat, "lon": lon, "cells": cells,
            "county": [sens[i]["county_fips"] for i in ids], "a": a, "b": b, "humidity": hum, "pm": pm,
            "nowcast": nowcast, "rh_sensor": cc["rh_sensor"], "rh_used": cc["rh_used"], "weather": wx,
            "missing": cc["missing"], "disagree": cc["disagree"], "rh_fallback": cc["rh_fallback"],
            "off_grid_rows": off_grid}


def build_table(P: dict) -> pd.DataFrame:
    times, pm, nc = P["times"], P["pm"], P["nowcast"]
    fresh = F.fresh(pm)
    feats = F.build(times, P["ids"], P["lat"], P["lon"], pm, P["rh_sensor"], P["weather"], fresh, nowcast=nc)
    ti = pd.DatetimeIndex(times)
    row_t = pd.Index(ti).get_indexer(pd.DatetimeIndex(feats["time_utc"]))
    col_s = pd.Index(P["ids"]).get_indexer(feats["sensor_index"])
    fm = F.future_max(nc)
    feats["max3"] = fm[row_t, col_s].astype(np.float32)
    feats["y1"] = np.where(np.isfinite(feats["max3"]), (feats["max3"] >= C.LEVEL1).astype(float), np.nan)
    feats["y2"] = np.where(np.isfinite(feats["max3"]), (feats["max3"] >= C.LEVEL2).astype(float), np.nan)
    local = pd.DatetimeIndex(feats["time_utc"]).tz_convert(C.LOCAL_TZ)
    feats["split"] = split_of(local.date)
    later = (local + pd.Timedelta(hours=C.HORIZON_H)).date
    feats["embargo"] = split_of(later) != feats["split"].to_numpy()
    held = set(held_out_sensors(P["ids"]))
    feats["held_out"] = feats["sensor_index"].isin(held)
    county = dict(zip(P["ids"].tolist(), P["county"]))
    feats["county_fips"] = feats["sensor_index"].map(county)
    return feats


def summarise(P: dict, table: pd.DataFrame) -> dict:
    from .events import find_events
    pm, nc = P["pm"], P["nowcast"]
    ids = P["ids"]
    has_raw = np.isfinite(P["a"]) | np.isfinite(P["b"])
    in_dallas = np.array([c == C.OPERATING_COUNTY for c in P["county"]])
    local_dates = pd.DatetimeIndex(P["times"]).tz_convert(C.LOCAL_TZ).date
    split = split_of(local_dates)
    held = set(held_out_sensors(ids))
    per_split = {}
    for name in C.SPLITS:
        rows = split == name
        sub = table[table["split"] == name]
        lab = sub[sub["y1"].notna()]
        ev = find_events(nc[rows], C.LEVEL1)
        ev2 = find_events(nc[rows], C.LEVEL2)
        trainers = ~np.isin(ids, list(held))
        per_split[name] = {
            "dates_local": list(C.SPLITS[name]),
            "sensors_with_valid_hours": int((np.isfinite(pm[rows]).sum(axis=0) > 0).sum()),
            "sensor_hours_valid": int(np.isfinite(pm[rows]).sum()),
            "nowcast_hours_ge_35_5": int((nc[rows] >= C.LEVEL1).sum()),
            "level1_events_all_sensors": int(len(ev)),
            "level1_events_training_sensors": int(sum(1 for e in ev if trainers[e["col"]])),
            "level2_events_all_sensors": int(len(ev2)),
            "level2_events_training_sensors": int(sum(1 for e in ev2 if trainers[e["col"]])),
            "labeled_rows": int(len(lab)),
            "labeled_rows_positive": int((lab["y1"] == 1).sum()),
            "labeled_rows_negative": int((lab["y1"] == 0).sum()),
        }
    return {
        "written_by": "python -m alerts.dataset",
        "written_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "hours_in_grid": len(P["times"]),
        "grid_utc": [P["times"][0].isoformat(), P["times"][-1].isoformat()],
        "sensors_with_any_row": int(has_raw.any(axis=0).sum()),
        "sensors_with_valid_hours": int(np.isfinite(pm).any(axis=0).sum()),
        "dallas_county_sensors_with_valid_hours": int((np.isfinite(pm).any(axis=0) & in_dallas).sum()),
        "held_out_sensors": sorted(held),
        "held_out_count": len(held),
        "held_out_share": C.HELD_OUT_SHARE,
        "raw_sensor_hours": int(has_raw.sum()),
        "dropped_missing_channel": int((P["missing"] & has_raw).sum()),
        "dropped_ab_disagree": int(P["disagree"].sum()),
        "rh_from_open_meteo": int(P["rh_fallback"].sum()),
        "rows_off_the_hour_floored": int(P["off_grid_rows"]),
        "sensor_hours_valid": int(np.isfinite(pm).sum()),
        "nowcast_hours": int(np.isfinite(nc).sum()),
        "nowcast_hours_ge_35_5": int((nc >= C.LEVEL1).sum()),
        "nowcast_hours_ge_55_5": int((nc >= C.LEVEL2).sum()),
        "hourly_pm_hours_ge_35_5": int((pm >= C.LEVEL1).sum()),
        "table_rows_fresh": int(len(table)),
        "table_rows_labeled": int(table["y1"].notna().sum()),
        "weather_missing_share": {k: float(table[k].isna().mean()) for k in
                                  ("w_temp", "w_rh", "w_wind_speed", "w_wind_dir_sin", "w_precip", "w_blh")},
        "splits": per_split,
    }


def save_panel(P: dict) -> None:
    np.savez_compressed(PANEL, times_s=(P["times"].asi8 // 10**9), ids=P["ids"], lat=P["lat"], lon=P["lon"],
                        county=np.array(P["county"]), cells=np.array(P["cells"]), a=P["a"], b=P["b"],
                        humidity=P["humidity"], pm=P["pm"], nowcast=P["nowcast"], rh_sensor=P["rh_sensor"],
                        rh_used=P["rh_used"], **{f"wx_{k}": v for k, v in P["weather"].items()})


def load_panel(path: Path = PANEL) -> dict:
    z = np.load(path, allow_pickle=False)
    P = {k: z[k] for k in z.files}
    P["times"] = pd.DatetimeIndex(pd.to_datetime(P.pop("times_s"), unit="s", utc=True))
    P["weather"] = {k[3:]: P.pop(k) for k in list(P) if k.startswith("wx_")}
    P["county"] = [str(c) for c in P["county"]]
    P["cells"] = [str(c) for c in P["cells"]]
    return P


def main():
    P = build_panel()
    print(f"panel: {len(P['times'])} hours x {len(P['ids'])} sensors", flush=True)
    save_panel(P)
    table = build_table(P)
    table.to_parquet(TABLE, index=False)
    print(f"table: {len(table):,} fresh rows, {int(table['y1'].notna().sum()):,} labeled", flush=True)
    s = summarise(P, table)
    SUMMARY.parent.mkdir(parents=True, exist_ok=True)
    SUMMARY.write_text(json.dumps(s, indent=1) + "\n")
    print(json.dumps({k: v for k, v in s.items() if k != "held_out_sensors"}, indent=1))


if __name__ == "__main__":
    main()
