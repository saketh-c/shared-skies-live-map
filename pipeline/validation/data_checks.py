"""Counts about the training tables that the documents quote, written to one
JSON file so nothing is typed by hand.

    python -m pipeline.validation.data_checks

Writes docs/validation/results/data_checks.json:

  weather_source   D4. In the production table (p2_processed_v2.xls) and in the
                   August table (v3): how many sensors have weather from NASA
                   POWER, from Open-Meteo, or from both; the same count inside
                   DFW, for several ways of drawing DFW, among all sensors and
                   among the Texas sensors the production model trained on;
                   the humidity gap between the two groups of DFW sensors on
                   days when both reported (different sensors, so place and
                   source are mixed); and the paired gap, the same sensor and
                   day read from NASA POWER (v3) and from Open-Meteo (v4).
  legacy_rows      D3. How many rows of the legacy file are in each table and
                   what share of the production model's Texas training targets
                   they are.
  nearest_sensor   D1. The median distance from a sensor to the nearest other
                   sensor, under each way of counting it.
  v4_oddities      Exact-zero readings and readings above the training cap in
                   the repaired table (left in place; reported as open).
"""
from __future__ import annotations

import json
import os
import sys

import numpy as np
import pandas as pd

from . import analysis, config as C, datasets, provenance
from .data import haversine_km

PRODUCTION = os.path.join(C.ROOT, "p2_processed_v2.xls")          # a CSV despite its name
V3 = os.path.join(C.ROOT, "8-8-26 huge retrain", "dataset", "p2_processed_v3.parquet")
LEGACY = os.path.join(C.ROOT, "p2_processed.xls")


DFW_RADII_KM = (45.0, 50.0, 60.0, C.CITIES["DFW"][2])     # the last one is the harness's own DFW


def _dfw_km(lat, lon):
    la, lo, _ = C.CITIES["DFW"]
    return haversine_km(np.asarray(lat, float), np.asarray(lon, float), la, lo)


def _prep(df):
    d = df[["sensor_id", "date", "weather_source", "latitude", "longitude", "humidity"]].copy()
    d["sensor_id"] = d["sensor_id"].astype(str)
    d["weather_source"] = d["weather_source"].fillna("none")
    return d


def weather_fingerprint(df, train_sensors=None):
    """Sensors by the weather source(s) of their rows, statewide and in DFW."""
    d = _prep(df)
    per = d.groupby("sensor_id")["weather_source"].agg(lambda s: frozenset(s))
    pos = d.groupby("sensor_id")[["latitude", "longitude"]].first()
    km = pd.Series(_dfw_km(pos["latitude"], pos["longitude"]), index=pos.index)
    train = None if train_sensors is None else {str(x) for x in train_sensors}

    def count(ids):
        p = per.loc[per.index.isin(list(ids))]
        only = lambda src: int(p.apply(lambda t: set(t) - {"none"} == {src}).sum())
        return {"sensors": int(len(p)),
                "nasa_power_only": only("nasa_power"),
                "open_meteo_only": only("open_meteo"),
                "both_sources": int(p.apply(lambda t: {"nasa_power", "open_meteo"} <= set(t)).sum()),
                "no_source_recorded_only": int(p.apply(lambda t: set(t) == {"none"}).sum())}

    def gap(ids):
        """Days when sensors of both sources reported: NASA POWER group mean minus Open-Meteo group mean."""
        dd = d[d["sensor_id"].isin(list(ids)) & d["weather_source"].isin(["nasa_power", "open_meteo"])]
        g = dd.groupby(["date", "weather_source"])["humidity"].mean().unstack()
        if not {"nasa_power", "open_meteo"} <= set(g.columns):
            return {"days_with_both_sources": 0}
        g = g.dropna()
        diff = g["nasa_power"] - g["open_meteo"]
        return {"days_with_both_sources": int(len(g)),
                "nasa_power_minus_open_meteo": float(diff.mean()),
                "median_difference": float(diff.median()),
                "sd_of_daily_difference": float(diff.std())}

    out = {"all_sensors": count(per.index),
           "rows_by_source": {str(k): int(v) for k, v in d["weather_source"].value_counts().items()}}
    if train is not None:
        out["texas_training_sensors"] = count(train)
    out["dfw_by_radius_km"] = {}
    for r in DFW_RADII_KM:
        ids = set(km.index[km <= r])
        e = {"all_sensors": count(ids), "humidity_gap_all_sensors": gap(ids)}
        if train is not None:
            e["texas_training_sensors"] = count(ids & train)
            e["humidity_gap_texas_training_sensors"] = gap(ids & train)
        out["dfw_by_radius_km"]["%g" % r] = e
    return out


def paired_humidity(v3, v4):
    """The same sensor and day, read from NASA POWER (the August table) and
    from Open-Meteo (the repaired table). This separates the source from the
    place, which the group comparison above cannot."""
    a = _prep(v3)
    a = a[a["weather_source"] == "nasa_power"][["sensor_id", "date", "humidity", "latitude", "longitude"]]
    b = v4[["sensor_id", "date", "humidity"]].copy()
    b["sensor_id"] = b["sensor_id"].astype(str)
    m = a.merge(b, on=["sensor_id", "date"], suffixes=("_nasa_power", "_open_meteo")).dropna(
        subset=["humidity_nasa_power", "humidity_open_meteo"])
    m["diff"] = m["humidity_nasa_power"] - m["humidity_open_meteo"]

    def summ(x):
        per_sensor = x.groupby("sensor_id")["diff"].mean()
        return {"sensor_days": int(len(x)), "sensors": int(x["sensor_id"].nunique()),
                "nasa_power_mean": float(x["humidity_nasa_power"].mean()),
                "open_meteo_mean": float(x["humidity_open_meteo"].mean()),
                "nasa_power_minus_open_meteo": float(x["diff"].mean()),
                "mean_absolute_difference": float(x["diff"].abs().mean()),
                "per_sensor_mean_difference_p10_p50_p90": [float(q) for q in np.percentile(per_sensor, [10, 50, 90])]}

    out = {"all": summ(m)}
    km = _dfw_km(m["latitude"], m["longitude"])
    for r in DFW_RADII_KM:
        x = m[km <= r]
        if len(x):
            out["dfw_%g_km" % r] = summ(x)
    return out


def nearest_sensor(ds):
    """Median km from a sensor to the nearest other sensor, several ways."""
    D = np.where(ds.DK >= 0, ds.DK, np.inf)
    tgt, pool = ds.target_ok, ds.pool_ok
    tx = ds.in_tx
    f = lambda rows, cols: float(np.median(D[np.ix_(rows, cols)].min(axis=1)))
    out = {"texas_target_to_any_screened_sensor": f(tgt, pool),
           "texas_target_to_texas_target": f(tgt, tgt),
           "any_screened_to_any_screened": f(pool, pool),
           "texas_sensor_to_any_sensor_in_the_table": f(tx, np.ones(ds.S, bool)),
           "any_sensor_to_any_sensor_in_the_table": f(np.ones(ds.S, bool), np.ones(ds.S, bool)),
           "sensors_in_the_table": int(ds.S), "screened": int(pool.sum()), "texas_targets": int(tgt.sum())}
    out.update(nearest_sensor_by_row(ds))
    return out


def nearest_sensor_as_the_trainer_prints_it(raw):
    """The figure the trainer prints while it builds dist_to_nearest_sensor
    (03_train_enhanced.load_data: "dist_to_nearest_sensor: median=..."):
    every sensor in the table before the trainer's sensor QC, in Texas or
    not, placed at its first row with a date and a reading; the median km to
    the nearest other such sensor."""
    raw = raw.assign(date=pd.to_datetime(raw["date"], errors="coerce")).dropna(subset=["date", "pm25"])
    s = raw[["sensor_id", "latitude", "longitude"]].drop_duplicates("sensor_id")
    lat, lon = s["latitude"].to_numpy(float), s["longitude"].to_numpy(float)
    d = np.empty(len(s))
    for i in range(len(s)):
        k = haversine_km(lat[i], lon[i], lat, lon)
        k[i] = np.inf
        d[i] = k.min()
    return {"every_sensor_before_sensor_qc_as_the_trainer_prints_it": float(np.median(d)),
            "sensors_before_sensor_qc": int(len(s))}


def nearest_sensor_by_row(ds):
    """The same median taken over the Texas target rows (sensor-days) instead
    of over sensors, so busy sensors count more: to the nearest screened
    sensor, and to the nearest screened sensor that reported that same day
    (the neighbour a leave-one-sensor-out fold actually keeps)."""
    D = np.where(ds.DK >= 0, ds.DK, np.inf)
    rows = np.where(ds.target_ok[ds.si])[0]
    si, di = ds.si[rows], ds.di[rows]
    static = D[:, ds.pool_ok].min(axis=1)[si]
    same = np.full(len(rows), np.inf)
    for d in np.unique(di):
        k = np.where(di == d)[0]
        rep = np.where(ds.M[d] > 0)[0]          # screened sensors with a reading that day
        if len(rep):
            same[k] = D[np.ix_(si[k], rep)].min(axis=1)
    return {"texas_target_rows": int(len(rows)),
            "texas_target_rows_to_any_screened_sensor": float(np.median(static)),
            "texas_target_rows_to_screened_sensor_reporting_that_day": float(np.median(same)),
            "texas_target_rows_with_no_other_sensor_reporting_that_day": int(np.isinf(same).sum())}


def oddities(ds, frame):
    """Exact zeros and readings above the cap in the repaired table."""
    pm = frame["pm25"].to_numpy(float)
    zero = pm == 0.0
    per = frame.loc[zero].groupby("sensor_id").size().sort_values(ascending=False)
    out = {"rows": int(len(frame)),
           "exact_zero_rows": int(zero.sum()),
           "exact_zero_share": float(zero.mean()),
           "sensors_with_an_exact_zero": int(per.size),
           "share_of_zero_rows_on_the_ten_sensors_with_most": float(per.head(10).sum() / max(int(zero.sum()), 1)),
           "rows_above_the_training_cap": int((pm > C.PM25_TRAIN_CAP).sum()),
           "rows_above_the_training_cap_in_texas": int(((pm > C.PM25_TRAIN_CAP) & frame["in_tx"].to_numpy(bool)).sum()),
           "training_cap": C.PM25_TRAIN_CAP}
    # zeros at screened Texas targets, with what the neighbours within 50 km read that day
    z = np.where((ds.y == 0.0) & ds.target_ok[ds.si])[0]
    out["exact_zero_rows_by_pm_channel"] = {str(k): int(v) for k, v in frame.loc[zero, "pm_channel"].value_counts().items()}
    out["exact_zero_rows_in_texas"] = int((zero & frame["in_tx"].to_numpy(bool)).sum())
    if len(z):
        W = ((ds.DK >= 0) & (ds.DK <= 50.0) & ds.pool_ok[None, :]).astype(float)
        cnt = (ds.M @ W.T)[ds.di[z], ds.si[z]]
        with np.errstate(all="ignore"):
            mu = (ds.Y @ W.T)[ds.di[z], ds.si[z]] / cnt
        ok = cnt >= 3
        out["zero_rows_at_screened_texas_targets"] = int(len(z))
        out["of_those_with_three_or_more_neighbours_within_50_km"] = int(ok.sum())
        if ok.any():
            out["share_of_those_where_neighbours_average_above_5"] = float((mu[ok] > 5.0).mean())
            out["median_neighbour_average_on_those_days"] = float(np.median(mu[ok]))
    return out


def build():
    out = {"written_by": "python -m pipeline.validation.data_checks", **provenance.stamp()}

    prod_raw = pd.read_csv(PRODUCTION, usecols=["sensor_id", "date", "pm25", "latitude", "longitude",
                                                 "humidity", "weather_source"], parse_dates=["date"])
    ds_prod, frame_prod = datasets.get_with_frame("production")
    train_ids = set(ds_prod.sensors.loc[ds_prod.target_ok, "sensor_id"].astype(str))
    v3 = pd.read_parquet(V3, columns=["sensor_id", "date", "pm25", "latitude", "longitude", "humidity",
                                      "weather_source"])
    v4 = pd.read_parquet(C.TABLE_V4)
    out["weather_source"] = {
        "dfw_centre_lat_lon": list(C.CITIES["DFW"][:2]),
        "production_table": weather_fingerprint(prod_raw, train_ids),
        "august_table_v3": weather_fingerprint(v3),
        "repaired_table_v4": weather_fingerprint(v4),
        "same_sensor_day_nasa_power_vs_open_meteo_humidity": paired_humidity(v3, v4),
    }

    # D3: legacy sensor-days in each table
    leg = pd.read_csv(LEGACY, usecols=["sensor_id", "date"], parse_dates=["date"])
    key = set(zip(leg["sensor_id"].astype(int), leg["date"].dt.normalize()))

    def n_legacy(df):
        k = list(zip(df["sensor_id"].astype(int), pd.to_datetime(df["date"]).dt.normalize()))
        return np.fromiter((x in key for x in k), bool, len(k))
    tx_train = frame_prod["in_tx"].to_numpy(bool) & (frame_prod["pm25"].to_numpy(float) <= C.PM25_TRAIN_CAP)
    is_leg = n_legacy(frame_prod)
    out["legacy_rows"] = {
        "legacy_file_rows": int(len(leg)), "legacy_file_sensors": int(leg["sensor_id"].nunique()),
        "legacy_file_years": sorted(int(y) for y in leg["date"].dt.year.unique()),
        "production_table_rows_on_a_legacy_sensor_day": int(n_legacy(prod_raw).sum()),
        "production_texas_training_target_rows": int(tx_train.sum()),
        "of_those_on_a_legacy_sensor_day": int((is_leg & tx_train).sum()),
        "share_of_production_texas_training_targets": float((is_leg & tx_train).sum() / max(int(tx_train.sum()), 1)),
        "repaired_table_rows_on_a_legacy_sensor_day_from_the_old_pull": int(
            (n_legacy(v4) & (v4["pm_source"].to_numpy() == "purpleair_history_2026_05")).sum()),
    }

    ds_v4, frame_v4 = datasets.get_with_frame("v4")
    out["nearest_sensor_km_median"] = {
        "production_table": {**nearest_sensor(ds_prod), **nearest_sensor_as_the_trainer_prints_it(prod_raw)},
        "repaired_table_v4": {**nearest_sensor(ds_v4), **nearest_sensor_as_the_trainer_prints_it(v4)}}
    out["v4_oddities"] = oddities(ds_v4, frame_v4)
    return out


def main(argv=None):
    out = build()
    path = analysis.write_json(out, "data_checks.json")
    w = out["weather_source"]["production_table"]
    print("production table: %(nasa_power_only)d sensors NASA POWER only, %(open_meteo_only)d Open-Meteo only, "
          "%(both_sources)d both" % w["all_sensors"])
    for r, e in w["dfw_by_radius_km"].items():
        t, g = e["texas_training_sensors"], e["humidity_gap_texas_training_sensors"]
        print("DFW within %s km, Texas training sensors: %d NASA POWER, %d Open-Meteo; group humidity gap %s on %d days"
              % (r, t["nasa_power_only"], t["open_meteo_only"],
                 ("%+.2f" % g["nasa_power_minus_open_meteo"]) if g["days_with_both_sources"] else "n/a",
                 g["days_with_both_sources"]))
    for k, e in out["weather_source"]["same_sensor_day_nasa_power_vs_open_meteo_humidity"].items():
        print("same sensor-day humidity, NASA POWER minus Open-Meteo, %s: %+.2f over %d sensor-days (%d sensors)"
              % (k, e["nasa_power_minus_open_meteo"], e["sensor_days"], e["sensors"]))
    print("legacy share of production Texas training targets: %.3f" % out["legacy_rows"]["share_of_production_texas_training_targets"])
    print("median nearest sensor:", json.dumps(out["nearest_sensor_km_median"]))
    print("wrote", os.path.relpath(path, C.ROOT))


if __name__ == "__main__":
    sys.exit(main())
