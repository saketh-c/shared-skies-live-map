"""The repaired training table (pipeline/training_table_v4.parquet, built by
pipeline/build_training_table.py). These tests read the real table and the
real legacy file, both tracked in the repo.

What they pin down (Phase 1 of docs/validation/REPORT.md):
    no legacy rows, one weather source, no duplicate sensor-days,
    the PM2.5 channel recorded on every row, plausible ranges, UTC days,
    and no demographic column carried along.
"""
import hashlib
import json
import os

import numpy as np
import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABLE = os.path.join(ROOT, "pipeline", "training_table_v4.parquet")
REPORT = os.path.join(ROOT, "pipeline", "training_table_v4.report.json")
LEGACY = os.path.join(ROOT, "p2_processed.xls")
WEATHER = ["temperature", "humidity", "pressure", "wind_speed", "wind_gusts", "precipitation"]

pytestmark = pytest.mark.skipif(not os.path.exists(TABLE), reason="the v4 table has not been built")


@pytest.fixture(scope="module")
def df():
    return pd.read_parquet(TABLE)


@pytest.fixture(scope="module")
def rep():
    with open(REPORT) as f:
        return json.load(f)


@pytest.fixture(scope="module")
def legacy_keys():
    leg = pd.read_csv(LEGACY, encoding="utf-8-sig", low_memory=False, usecols=["sensor_id", "date"])
    leg["date"] = pd.to_datetime(leg["date"], errors="coerce").dt.normalize()
    leg = leg.dropna()
    leg["sensor_id"] = leg["sensor_id"].astype("int64")
    return leg.drop_duplicates()


# ── D3: no legacy rows ───────────────────────────────────────────────────────
def test_no_row_comes_from_the_legacy_file(df, legacy_keys):
    assert set(df["pm_source"]) == {"purpleair_history_2026_05", "purpleair_history_2026_08"}
    # every sensor-day the legacy file has is either gone or was fetched again
    # from PurpleAir in August; none is still the copied legacy value
    m = df.merge(legacy_keys.assign(in_legacy_file=True), on=["sensor_id", "date"], how="left")
    on_legacy_days = m[m["in_legacy_file"].eq(True)]
    assert len(on_legacy_days) > 0
    assert set(on_legacy_days["pm_source"]) == {"purpleair_history_2026_08"}


def test_the_dropped_rows_are_accounted_for(df, rep):
    leg = rep["legacy"]
    assert leg["legacy_rows_dropped"] == leg["of_those_in_old_part"] > 0
    assert rep["v3"]["rows"] - leg["legacy_rows_dropped"] == rep["v4"]["rows"] == len(df)
    # matched by sensor and date, not by value: a refetched raw reading that
    # happens to equal the legacy value is kept
    assert leg["match_by_value_alone_would_drop"] == leg["legacy_rows_dropped"] + leg["refetched_rows_equal_to_legacy_value"]
    kept = pd.DataFrame(leg["refetched_rows_equal_to_legacy_value_detail"])
    if len(kept):
        kept["date"] = pd.to_datetime(kept["date"])
        got = df.merge(kept, on=["sensor_id", "date"], suffixes=("", "_kept"))
        assert len(got) == len(kept) and (got["pm_source"] == "purpleair_history_2026_08").all()


# ── D4: one weather source ───────────────────────────────────────────────────
def test_every_row_has_open_meteo_weather_and_no_gaps(df, rep):
    assert list(df["weather_source"].unique()) == ["open_meteo"]
    assert "nasa_power" not in rep["weather"]["rows_by_source_after"]
    assert set(df["weather_pull"]) <= {"2026-05", "2026-08", "2026-12"}
    assert df[WEATHER].notna().all().all()
    assert rep["weather"]["sensors_still_missing_a_pull"] == 0


def test_weather_pull_vintages_follow_the_rule_the_builder_states(df):
    """All weather is Open-Meteo; what differs is WHEN it was pulled. A sensor
    that ever had another source was pulled again in December 2026 for its
    whole record. Every other row keeps the Open-Meteo value that arrived with
    its PM2.5 reading (the May or the August pull)."""
    dec = df["weather_pull"] == "2026-12"
    per_sensor = df.groupby("sensor_id")["weather_pull"].agg(lambda s: frozenset(s))
    assert all(v == {"2026-12"} for v in per_sensor if "2026-12" in v)      # a re-pulled sensor is re-pulled entirely
    with_pm = df.loc[~dec, "pm_source"].map({"purpleair_history_2026_05": "2026-05",
                                              "purpleair_history_2026_08": "2026-08"})
    assert (df.loc[~dec, "weather_pull"] == with_pm).all()


# ── shape ────────────────────────────────────────────────────────────────────
def test_no_duplicate_sensor_days(df):
    assert not df.duplicated(["sensor_id", "date"]).any()


def test_the_pm_channel_is_recorded_on_every_row(df):
    assert df["pm_channel"].notna().all() and df["pm_source"].notna().all()
    pairs = set(map(tuple, df[["pm_source", "pm_channel"]].drop_duplicates().to_numpy()))
    assert pairs == {("purpleair_history_2026_05", "pm2.5_atm"),
                     ("purpleair_history_2026_08", "pm2.5_atm_a_b_mean")}


def test_days_are_whole_utc_days(df, rep):
    assert rep["day_convention"] == "UTC"
    assert str(df["date"].dtype).startswith("datetime64") and df["date"].dt.tz is None
    assert (df["date"] == df["date"].dt.normalize()).all()
    assert df["date"].min() >= pd.Timestamp("2021-01-01") and df["date"].max() <= pd.Timestamp("2026-08-07")
    # the calendar columns are the UTC day's
    assert (df["month"] == df["date"].dt.month).all()
    assert (df["dow"] == df["date"].dt.dayofweek).all()
    assert (df["day_of_year"] == df["date"].dt.dayofyear).all()


def test_values_are_in_plausible_ranges(df):
    def within(col, lo, hi):
        v = df[col].dropna()
        assert v.between(lo, hi).all(), "%s outside [%g, %g]: %g to %g" % (col, lo, hi, v.min(), v.max())
    assert np.isfinite(df["pm25"]).all()
    within("pm25", 0.0, 500.0)                 # daily mean, ug/m3 (PurpleAir saturates far above this)
    within("latitude", 25.0, 37.5)             # Texas and a ring of neighbour-only sensors
    within("longitude", -108.0, -92.5)
    within("temperature", -30.0, 45.0)         # daily mean, deg C
    within("humidity", 0.0, 100.0)
    within("pressure", 650.0, 1060.0)          # surface pressure, hPa (high ground in the west)
    within("wind_speed", 0.0, 45.0)            # daily max at 10 m, m/s
    within("wind_gusts", 0.0, 70.0)
    within("precipitation", 0.0, 500.0)        # mm per day
    within("aod", 0.0, 5.0)
    within("cams_pm25", 0.0, 500.0)
    assert set(df["hms_smoke"].unique()) <= {0, 1, 2, 3}
    assert (df["wind_gusts"] >= df["wind_speed"] - 1e-6).all()      # km/h would break this
    assert df["temperature"].median() > 5 and df["pressure"].median() > 900
    # the interaction columns are the production formulas on the repaired weather
    np.testing.assert_allclose(df["temp_x_humidity"], df["temperature"] * df["humidity"] / 100.0)
    np.testing.assert_allclose(df["wind_x_temp"], df["wind_speed"] * df["temperature"] / 100.0)


def test_each_sensor_has_one_position_and_one_texas_flag(df):
    g = df.groupby("sensor_id")
    assert (g["latitude"].nunique() == 1).all() and (g["longitude"].nunique() == 1).all()
    assert (g["in_tx"].nunique() == 1).all()
    assert df["in_tx"].dtype == bool
    assert df.loc[df["in_tx"], "GEOID"].str.startswith("48").all()


def test_aerosol_columns_are_missing_only_before_the_archive_starts(df):
    late = df["date"] >= pd.Timestamp("2022-08-03")
    assert df.loc[~late, ["aod", "cams_pm25"]].isna().all().all()      # nothing invented before the archive
    assert df.loc[late, "aod"].isna().mean() < 0.001


def test_no_demographic_or_ejscreen_column_is_carried(df):
    from pipeline.validation import config as C
    carried = set(df.columns) & (C.FORBIDDEN_FEATURES - {"GEOID", "sensor_id", "pm25"})
    assert carried == set()


def test_the_report_describes_this_exact_file(df, rep):
    h = hashlib.sha256()
    with open(TABLE, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    assert rep["v4"]["sha256"] == h.hexdigest()
    assert rep["v4"]["rows"] == len(df) and rep["v4"]["sensors"] == df["sensor_id"].nunique()
    assert rep["v4"]["rows_by_pm_source"] == df["pm_source"].value_counts().to_dict()
    assert rep["repairs"] == {"drop_legacy_rows": True, "one_weather_source": True}
