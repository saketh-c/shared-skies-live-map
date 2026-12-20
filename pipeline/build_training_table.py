"""Build the repaired training table (v4) from the August table (v3).

    python pipeline/build_training_table.py            # needs the weather pull to be complete
    python pipeline/build_training_table.py --allow-incomplete   # dry run while it is still pulling

Reads (none of these is modified):
    8-8-26 huge retrain/dataset/p2_processed_v3.parquet   the August table
    p2_processed.xls                                      the 2025 legacy file
    8-8-26 huge retrain/dataset/sensor_tx_membership.csv  in or out of Texas
    pipeline/data_pull_cache/openmeteo_archive/om_*.json  pipeline/pull_weather_openmeteo.py
    pipeline/hms_smoke_by_sensor_v4.parquet               pipeline/extend_covariates.py
    pipeline/airquality_by_cell_v4.parquet                pipeline/extend_covariates.py
Writes:
    pipeline/training_table_v4.parquet
    pipeline/training_table_v4.report.json     every count quoted in the docs comes from here

What changes against v3, and why (defect numbers from docs/validation/REPORT.md):

D3  Mixed PM2.5 scale. Rows copied from p2_processed.xls are not raw
    pm2.5_atm. A row is a legacy row when its (sensor, day) is in that file
    AND it sits in the part of v3 that came from the old production table
    (the old pull skipped every sensor-day the legacy file already had, so
    all such rows are copies). They are dropped. Equal value alone is not the
    test: four refetched raw rows happen to equal the legacy value at 0.0.
    Every row now carries pm_channel and pm_source.

D4  Weather source was a sensor fingerprint (each sensor had Open-Meteo or
    NASA POWER, almost never both). Every sensor that had any row from another
    source gets its whole weather history from the Open-Meteo archive. Sensors
    that were Open-Meteo throughout keep their values unless a newer pull is in
    the cache; weather_pull records which pull each row came from.

Other columns
    hms_smoke, aod, cams_pm25   merged here so the table is self-contained.
                                 aod and cams_pm25 stay missing before the CAMS
                                 archive starts (2022-08-03); nothing is filled.
    in_tx                        from the membership file; the sensors missing
                                 from it get the same point-in-polygon test.
    EJScreen and demographic columns of v3 are NOT carried over: they are not
    model inputs and leaving them out makes that hard to get wrong. GEOID is
    kept so anything can still be joined from backend/static/tract_lookup.parquet.

Days are UTC days throughout (PurpleAir daily averages, Open-Meteo with
timezone=UTC, CAMS hourly values averaged per UTC day).
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PIPE = os.path.join(ROOT, "pipeline")
V3 = os.path.join(ROOT, "8-8-26 huge retrain", "dataset", "p2_processed_v3.parquet")
LEGACY = os.path.join(ROOT, "p2_processed.xls")
MEMBERSHIP = os.path.join(ROOT, "8-8-26 huge retrain", "dataset", "sensor_tx_membership.csv")
TRACTS = os.path.join(ROOT, "backend", "static", "texas_all_tracts.geojson")
OM_CACHE = os.path.join(PIPE, "data_pull_cache", "openmeteo_archive")
HMS = os.path.join(PIPE, "hms_smoke_by_sensor_v4.parquet")
AQ = os.path.join(PIPE, "airquality_by_cell_v4.parquet")
OUT = os.path.join(PIPE, "training_table_v4.parquet")
REPORT = os.path.join(PIPE, "training_table_v4.report.json")

DAY_CONVENTION = "UTC"
GRID_DEG = 0.5
WEATHER = ["temperature", "humidity", "pressure", "wind_speed", "wind_gusts", "precipitation"]
OM_RENAME = {"temperature_2m_mean": "temperature", "relative_humidity_2m_mean": "humidity",
             "surface_pressure_mean": "pressure", "wind_speed_10m_max": "wind_speed",
             "wind_gusts_10m_max": "wind_gusts", "precipitation_sum": "precipitation"}
SEASON = {12: "winter", 1: "winter", 2: "winter", 3: "spring", 4: "spring", 5: "spring",
          6: "summer", 7: "summer", 8: "summer", 9: "fall", 10: "fall", 11: "fall"}
# v3 columns that are deliberately not carried into v4
NOT_CARRIED = ["lat", "lon", "POPULATION", "STATE_NAME", "CNTY_NAME", "ejf_score",
               "pct_people_of_color", "pct_low_income", "traffic_proximity",
               "superfund_proximity", "rmp_proximity", "diesel_pm_proximity",
               "pct_ling_isolated", "population", "hour", "city"]
COLUMNS = ["sensor_id", "date", "pm25", "pm_channel", "pm_source", "latitude", "longitude",
           "in_tx", "GEOID", "temperature", "humidity", "pressure", "wind_speed", "wind_gusts",
           "precipitation", "weather_source", "weather_pull", "hms_smoke", "aod", "cams_pm25",
           "month", "dow", "day_of_year", "month_sin", "month_cos", "dow_sin", "dow_cos",
           "doy_sin", "doy_cos", "temp_x_humidity", "wind_x_temp", "season"]


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_repulled_weather() -> pd.DataFrame:
    """Every om_<sensor>.json in the cache as one frame, in table units."""
    frames = []
    for p in sorted(glob.glob(os.path.join(OM_CACHE, "om_*.json"))):
        with open(p) as f:
            j = json.load(f)
        d = j["daily"]
        w = pd.DataFrame({OM_RENAME[k]: d[k] for k in OM_RENAME}).astype(float)
        w["date"] = pd.to_datetime(d["time"]).normalize()
        units = j.get("daily_units", {})
        if "km" in str(units.get("wind_speed_10m_max", "")).lower():
            raise SystemExit("%s: wind is not in m/s" % p)
        if j.get("utc_offset_seconds", 0) != 0:
            raise SystemExit("%s: not a UTC-day pull" % p)
        w["sensor_id"] = int(j["_request"]["sensor_id"])
        w["pulled"] = j["_request"]["pulled_at_utc"][:7]
        frames.append(w)
    if not frames:
        return pd.DataFrame(columns=WEATHER + ["date", "sensor_id", "pulled"])
    return pd.concat(frames, ignore_index=True)


def texas_test():
    """Point-in-polygon against the tract file, the same test as
    pipeline/09_audit_tx_membership.py (contains or touches)."""
    from shapely.geometry import Point, shape
    from shapely.strtree import STRtree
    with open(TRACTS) as f:
        gj = json.load(f)
    polys = []
    for feat in gj.get("features", []):
        try:
            g = shape(feat["geometry"])
        except Exception:
            continue
        if g.is_valid and not g.is_empty:
            polys.append(g)
    tree = STRtree(polys)

    def inside(lat, lon):
        pt = Point(lon, lat)
        return any(polys[int(i)].contains(pt) or polys[int(i)].touches(pt) for i in tree.query(pt))
    return inside


def build(drop_legacy: bool = True, unify_weather: bool = True, allow_incomplete: bool = False):
    """Returns (table, report). The two switches exist so the harness can
    score each repair separately (v3 as it was, then without the legacy rows,
    then with one weather source); the table that is written uses both."""
    rep = {"written_by": "pipeline/build_training_table.py", "day_convention": DAY_CONVENTION,
           "repairs": {"drop_legacy_rows": drop_legacy, "one_weather_source": unify_weather},
           "inputs": {os.path.relpath(p, ROOT): sha256(p) for p in (V3, LEGACY, MEMBERSHIP, HMS, AQ)}}

    df = pd.read_parquet(V3)
    df["date"] = pd.to_datetime(df["date"]).dt.normalize().astype("datetime64[ns]")
    df["sensor_id"] = df["sensor_id"].astype("int64")
    if df.duplicated(["sensor_id", "date"]).any():
        raise SystemExit("v3 has duplicate sensor-days")
    rep["v3"] = {"rows": int(len(df)), "sensors": int(df.sensor_id.nunique()),
                 "first_day": str(df.date.min().date()), "last_day": str(df.date.max().date()),
                 "weather_source_rows": {str(k): int(v) for k, v in
                                         df.weather_source.fillna("none").value_counts().items()},
                 "columns_not_carried": NOT_CARRIED}

    # ── provenance of the PM2.5 value ───────────────────────────────────────
    refetched = df["city"].eq("")            # August refetch (pa_v4); the old part has city = NaN
    if int(refetched.sum() + df["city"].isna().sum()) != len(df):
        raise SystemExit("unexpected value in the v3 'city' column; cannot tell the two parts apart")
    leg = pd.read_csv(LEGACY, encoding="utf-8-sig", low_memory=False,
                      usecols=["sensor_id", "date", "pm25"])
    leg["date"] = pd.to_datetime(leg["date"], errors="coerce").dt.normalize().astype("datetime64[ns]")
    leg = leg.dropna().rename(columns={"pm25": "pm_legacy"})
    leg["sensor_id"] = leg["sensor_id"].astype("int64")
    df = df.merge(leg, on=["sensor_id", "date"], how="left", validate="one_to_one")
    has_key = df["pm_legacy"].notna()
    same_val = has_key & ((df["pm25"] - df["pm_legacy"]).abs() < 1e-9)
    is_legacy = has_key & ~refetched
    df["pm_source"] = np.where(refetched, "purpleair_history_2026_08",
                               np.where(is_legacy, "legacy_p2_processed", "purpleair_history_2026_05"))
    df["pm_channel"] = np.where(refetched, "pm2.5_atm_a_b_mean",
                                np.where(is_legacy, "unknown_not_raw_atm", "pm2.5_atm"))
    ov = df[has_key & refetched]
    ov75 = ov[(ov.pm25 <= 75) & (ov.pm_legacy <= 75)]
    rep["legacy"] = {
        "legacy_file_rows": int(len(leg)), "legacy_file_sensors": int(leg.sensor_id.nunique()),
        "v3_rows_with_a_legacy_sensor_day": int(has_key.sum()),
        "of_those_in_old_part": int(is_legacy.sum()),
        "of_those_refetched": int((has_key & refetched).sum()),
        "old_part_rows_equal_to_legacy_value": int((same_val & ~refetched).sum()),
        "refetched_rows_equal_to_legacy_value": int((same_val & refetched).sum()),
        "refetched_rows_equal_to_legacy_value_detail": [
            {"sensor_id": int(s), "date": str(d.date()), "pm25": float(v)}
            for s, d, v in df.loc[same_val & refetched, ["sensor_id", "date", "pm25"]].itertuples(index=False)],
        "match_by_value_alone_would_drop": int(same_val.sum()),
        "legacy_rows_dropped": int(is_legacy.sum()) if drop_legacy else 0,
        "legacy_sensors_dropped_from": int(df.loc[is_legacy, "sensor_id"].nunique()),
        "same_sensor_day_legacy_vs_raw": {
            "sensor_days": int(len(ov)), "sensors": int(ov.sensor_id.nunique()),
            "legacy_mean": float(ov.pm_legacy.mean()), "raw_atm_mean": float(ov.pm25.mean()),
            "ratio_of_means": float(ov.pm_legacy.mean() / ov.pm25.mean()),
            "both_at_or_below_75": {"sensor_days": int(len(ov75)),
                                    "legacy_mean": float(ov75.pm_legacy.mean()),
                                    "raw_atm_mean": float(ov75.pm25.mean())}},
    }
    if int((is_legacy & ~same_val).sum()):
        raise SystemExit("old-part rows on legacy sensor-days whose value is NOT the legacy value: "
                         "the provenance rule needs another look")
    if drop_legacy:
        df = df[~is_legacy]
    df = df.drop(columns=["pm_legacy"]).reset_index(drop=True)
    refetched = df["city"].eq("")

    # ── weather: one source ──────────────────────────────────────────────────
    missing = []
    if unify_weather:
        w = load_repulled_weather()
        was = df["weather_source"].fillna("none")
        need = set(df.loc[was != "open_meteo", "sensor_id"])
        have = set(w["sensor_id"]) if len(w) else set()
        missing = sorted(need - have)
        rep["weather"] = {"sensors_needing_open_meteo": len(need),
                          "sensors_with_a_new_pull": int(len(have & set(df.sensor_id))),
                          "sensors_still_missing_a_pull": len(missing)}
        if missing and not allow_incomplete:
            raise SystemExit("%d sensors still have non-Open-Meteo weather and no pull in %s; run "
                             "pipeline/pull_weather_openmeteo.py first" % (len(missing), OM_CACHE))
        if missing:
            df = df[~df["sensor_id"].isin(missing)].reset_index(drop=True)
            refetched = df["city"].eq("")
            was = df["weather_source"].fillna("none")
            rep["weather"]["INCOMPLETE_dropped_sensors"] = len(missing)
        old_w = df[WEATHER].copy()
        df = df.merge(w.rename(columns={c: c + "_new" for c in WEATHER}), on=["sensor_id", "date"],
                      how="left", validate="one_to_one")
        repulled = df["pulled"].notna()
        for c in WEATHER:
            df[c] = np.where(repulled, df[c + "_new"], df[c])
        df["weather_pull"] = np.where(repulled, df["pulled"].fillna(""),
                                      np.where(refetched, "2026-08", "2026-05"))
        df["weather_source"] = "open_meteo"
        left = df.loc[~repulled & (was.to_numpy() != "open_meteo")]
        if len(left):
            raise SystemExit("%d rows would keep non-Open-Meteo weather" % len(left))
        cmp_ = {}
        for label, mask in (("rows_that_were_nasa_power", repulled & (was.to_numpy() == "nasa_power")),
                            ("rows_that_were_open_meteo_already", repulled & (was.to_numpy() == "open_meteo"))):
            block = {"rows": int(mask.sum())}
            for c in WEATHER:
                a, b = df.loc[mask, c].to_numpy(float), old_w.loc[mask.to_numpy(), c].to_numpy(float)
                ok = np.isfinite(a) & np.isfinite(b)
                if ok.sum():
                    block[c] = {"n": int(ok.sum()), "old_mean": float(b[ok].mean()),
                                "new_mean": float(a[ok].mean()),
                                "mean_new_minus_old": float((a[ok] - b[ok]).mean()),
                                "mean_abs_diff": float(np.abs(a[ok] - b[ok]).mean())}
            cmp_[label] = block
        rep["weather"].update({
            "rows_by_pull": {str(k): int(v) for k, v in df.weather_pull.value_counts().sort_index().items()},
            "sensors_by_pull": {str(k): int(v) for k, v in
                                df.groupby("weather_pull").sensor_id.nunique().sort_index().items()},
            "rows_by_source_after": {str(k): int(v) for k, v in df.weather_source.value_counts().items()},
            "missing_values_after": {c: int(df[c].isna().sum()) for c in WEATHER},
            "new_pull_vs_previous_value": cmp_})
        df = df.drop(columns=[c + "_new" for c in WEATHER] + ["pulled"])
    else:
        df["weather_source"] = df["weather_source"].fillna("none")
        df["weather_pull"] = np.where(refetched, "2026-08", "2026-05")
        rep["weather"] = {"rows_by_source_after": {str(k): int(v) for k, v in
                                                   df.weather_source.value_counts().items()}}

    # ── calendar and interaction columns (production formulas) ──────────────
    df["month"] = df["date"].dt.month
    df["dow"] = df["date"].dt.dayofweek
    df["day_of_year"] = df["date"].dt.dayofyear
    df["month_sin"] = np.sin(2 * np.pi * df["month"] / 12)
    df["month_cos"] = np.cos(2 * np.pi * df["month"] / 12)
    df["dow_sin"] = np.sin(2 * np.pi * df["dow"] / 7)
    df["dow_cos"] = np.cos(2 * np.pi * df["dow"] / 7)
    df["doy_sin"] = np.sin(2 * np.pi * df["day_of_year"] / 365)
    df["doy_cos"] = np.cos(2 * np.pi * df["day_of_year"] / 365)
    df["temp_x_humidity"] = df["temperature"] * df["humidity"] / 100.0
    df["wind_x_temp"] = df["wind_speed"] * df["temperature"] / 100.0
    df["season"] = df["month"].map(SEASON)

    # ── smoke and aerosol ────────────────────────────────────────────────────
    hms = pd.read_parquet(HMS)
    hms["sensor_id"] = hms["sensor_id"].astype("int64")
    hms["date"] = pd.to_datetime(hms["date"]).dt.normalize().astype("datetime64[ns]")
    df = df.merge(hms, on=["sensor_id", "date"], how="left", validate="one_to_one")
    df["hms_smoke"] = df["hms_smoke"].fillna(0).astype("int8")     # no polygon = no smoke
    aq = pd.read_parquet(AQ)
    aq["date"] = pd.to_datetime(aq["date"]).dt.normalize().astype("datetime64[ns]")
    df["cell_lat"] = (df["latitude"] / GRID_DEG).round() * GRID_DEG
    df["cell_lon"] = (df["longitude"] / GRID_DEG).round() * GRID_DEG
    df = df.merge(aq[["cell_lat", "cell_lon", "date", "aod", "cams_pm25"]],
                  on=["cell_lat", "cell_lon", "date"], how="left", validate="many_to_one")
    df = df.drop(columns=["cell_lat", "cell_lon"])
    after = df["date"] >= pd.Timestamp("2022-08-03")
    rep["covariates"] = {
        "hms_smoke_rows_by_tier": {str(k): int(v) for k, v in df.hms_smoke.value_counts().sort_index().items()},
        "aod_missing_rows": int(df.aod.isna().sum()),
        "aod_missing_rows_on_or_after_2022_08_03": int((df.aod.isna() & after).sum()),
        "cams_pm25_missing_rows_on_or_after_2022_08_03": int((df.cams_pm25.isna() & after).sum())}

    # ── in or out of Texas ───────────────────────────────────────────────────
    mem = pd.read_csv(MEMBERSHIP)
    mem["sensor_id"] = pd.to_numeric(mem["sensor_id"], errors="coerce").astype("Int64")
    known = dict(zip(mem["sensor_id"].astype("int64"), mem["in_tx"].astype(bool)))
    sensors = df.drop_duplicates("sensor_id")[["sensor_id", "latitude", "longitude"]]
    absent = sensors[~sensors["sensor_id"].isin(known.keys())]
    tested = {}
    if len(absent):
        inside = texas_test()
        tested = {int(s): bool(inside(float(a), float(b)))
                  for s, a, b in absent.itertuples(index=False)}
    known.update(tested)
    df["in_tx"] = df["sensor_id"].map(known).astype(bool)
    rep["texas"] = {"sensors_in_membership_file": int(len(sensors) - len(absent)),
                    "sensors_tested_here": {str(k): v for k, v in sorted(tested.items())},
                    "in_tx_sensors": int(df.loc[df.in_tx, "sensor_id"].nunique()),
                    "out_of_tx_sensors": int(df.loc[~df.in_tx, "sensor_id"].nunique()),
                    "in_tx_rows": int(df.in_tx.sum())}

    df["GEOID"] = df["GEOID"].astype(str).str.zfill(11)
    df = df[COLUMNS].sort_values(["sensor_id", "date"]).reset_index(drop=True)
    if df.duplicated(["sensor_id", "date"]).any():
        raise SystemExit("duplicate sensor-days in the output")
    rep["v4"] = {
        "rows": int(len(df)), "sensors": int(df.sensor_id.nunique()),
        "first_day": str(df.date.min().date()), "last_day": str(df.date.max().date()),
        "rows_by_year": {str(k): int(v) for k, v in df.groupby(df.date.dt.year).size().items()},
        "rows_by_pm_source": {str(k): int(v) for k, v in df.pm_source.value_counts().items()},
        "rows_by_pm_channel": {str(k): int(v) for k, v in df.pm_channel.value_counts().items()},
        "sensors_by_pm_source": {str(k): int(v) for k, v in
                                 df.groupby("pm_source").sensor_id.nunique().items()},
        "sensors_lost_entirely": int(rep["v3"]["sensors"] - df.sensor_id.nunique()),
        "columns": COLUMNS, "complete": not missing}
    return df, rep


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--allow-incomplete", action="store_true",
                    help="dry run while the weather pull is unfinished: sensors without "
                         "Open-Meteo weather are dropped and nothing is written")
    args = ap.parse_args()
    df, rep = build(allow_incomplete=args.allow_incomplete)
    if rep["v4"]["complete"]:
        df.to_parquet(OUT, index=False)
        rep["v4"]["sha256"] = sha256(OUT)
        with open(REPORT, "w") as f:
            json.dump(rep, f, indent=2)
        print("wrote %s (%d rows, %d sensors)" % (os.path.relpath(OUT, ROOT), len(df), df.sensor_id.nunique()))
    else:
        print("INCOMPLETE dry run: nothing written")
    print(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
