"""The counts behind the data-defect claims (pipeline/validation/data_checks.py)."""
import numpy as np
import pandas as pd

from pipeline.validation import config as C, data_checks as D


def _frame():
    la, lo, _ = C.CITIES["DFW"]
    days = pd.date_range("2024-01-01", periods=4)
    rows = []
    # two NASA POWER sensors and one Open-Meteo sensor in DFW, one mixed sensor far away
    for sid, (dlat, src, hum) in {"1": (0.00, "nasa_power", 70.0), "2": (0.05, "nasa_power", 72.0),
                                   "3": (0.10, "open_meteo", 60.0)}.items():
        for d in days:
            rows.append((sid, d, la + dlat, lo, src, hum))
    for i, d in enumerate(days):
        rows.append(("4", d, la - 5.0, lo, "nasa_power" if i < 2 else "open_meteo", 50.0))
    return pd.DataFrame(rows, columns=["sensor_id", "date", "latitude", "longitude", "weather_source", "humidity"])


def test_fingerprint_counts_sensors_by_source_and_handles_text_or_number_ids():
    df = _frame()
    out = D.weather_fingerprint(df, train_sensors=[1, 3])          # numbers here, text in the frame
    assert out["all_sensors"] == {"sensors": 4, "nasa_power_only": 2, "open_meteo_only": 1,
                                  "both_sources": 1, "no_source_recorded_only": 0}
    assert out["texas_training_sensors"]["sensors"] == 2
    r = "%g" % C.CITIES["DFW"][2]
    dfw = out["dfw_by_radius_km"][r]
    assert dfw["all_sensors"]["nasa_power_only"] == 2 and dfw["all_sensors"]["open_meteo_only"] == 1
    assert dfw["texas_training_sensors"] == {"sensors": 2, "nasa_power_only": 1, "open_meteo_only": 1,
                                             "both_sources": 0, "no_source_recorded_only": 0}
    # group gap: mean of the NASA POWER sensors (71) minus the Open-Meteo sensor (60), every day
    g = dfw["humidity_gap_all_sensors"]
    assert g["days_with_both_sources"] == 4 and abs(g["nasa_power_minus_open_meteo"] - 11.0) < 1e-9


def test_group_gap_is_absent_when_one_source_is_missing():
    df = _frame()
    df = df[df["sensor_id"] != "3"]
    r = "%g" % C.CITIES["DFW"][2]
    assert D.weather_fingerprint(df)["dfw_by_radius_km"][r]["humidity_gap_all_sensors"] == {"days_with_both_sources": 0}


def test_paired_humidity_compares_the_same_sensor_and_day():
    v3 = _frame()
    v4 = v3[["sensor_id", "date"]].copy()
    v4["sensor_id"] = v4["sensor_id"].astype(int)                   # the other table may hold numbers
    v4["humidity"] = 65.0
    out = D.paired_humidity(v3, v4)
    # NASA POWER rows only: sensors 1 and 2 (4 days each) and the first 2 days of sensor 4
    assert out["all"]["sensor_days"] == 10 and out["all"]["sensors"] == 3
    expect = (4 * (70 - 65) + 4 * (72 - 65) + 2 * (50 - 65)) / 10.0
    assert abs(out["all"]["nasa_power_minus_open_meteo"] - expect) < 1e-9
    r = "dfw_%g_km" % C.CITIES["DFW"][2]
    assert out[r]["sensor_days"] == 8 and abs(out[r]["nasa_power_minus_open_meteo"] - 6.0) < 1e-9


def test_nearest_sensor_by_row_weights_busy_sensors_and_uses_that_days_reporters():
    """Three sensors on a line 0, 10 and 30 km apart. Sensor 0 reports on
    three days, sensor 1 on one and sensor 2 on two."""
    from types import SimpleNamespace
    DK = np.array([[-1.0, 10.0, 30.0], [10.0, -1.0, 20.0], [30.0, 20.0, -1.0]])
    M = np.array([[1, 1, 0], [1, 0, 1], [1, 0, 1]], float)      # days x sensors
    di, si = np.nonzero(M)
    ds = SimpleNamespace(DK=DK, M=M, si=si, di=di, pool_ok=np.ones(3, bool), target_ok=np.ones(3, bool))
    r = D.nearest_sensor_by_row(ds)
    assert r["texas_target_rows"] == 6
    # rows: s0 x3 (10 km each), s1 x1 (10), s2 x2 (20) -> median 10
    assert r["texas_target_rows_to_any_screened_sensor"] == 10.0
    # same day: day0 s0-s1 10/10; day1 s0-s2 30/30; day2 s0-s2 30/30 -> median 30
    assert r["texas_target_rows_to_screened_sensor_reporting_that_day"] == 30.0
    assert r["texas_target_rows_with_no_other_sensor_reporting_that_day"] == 0


def test_nearest_sensor_as_the_trainer_prints_it_uses_every_sensor_at_its_first_valid_row():
    """Sensors at 0, 10 and 30 km up a meridian: nearest 10, 10 and 20 km, median
    10. Sensor 2's first row has no reading, so its place is its second row; a
    sensor with no reading at all is left out, as the trainer drops those rows."""
    from pipeline.validation.data import R_EARTH_KM
    deg = 180.0 / (np.pi * R_EARTH_KM)                           # degrees of latitude per km
    rows = [("0", "2024-01-01", 1.0, 30.0, -97.0),
            ("1", "2024-01-01", 1.0, 30.0 + 10 * deg, -97.0),
            ("2", "2024-01-01", np.nan, 30.0 + 11 * deg, -97.0),     # no reading: not its place
            ("2", "2024-01-02", 1.0, 30.0 + 30 * deg, -97.0),
            ("3", "2024-01-01", np.nan, 30.0 + 5 * deg, -97.0)]       # never a reading: left out
    raw = pd.DataFrame(rows, columns=["sensor_id", "date", "pm25", "latitude", "longitude"])
    r = D.nearest_sensor_as_the_trainer_prints_it(raw)
    assert r["sensors_before_sensor_qc"] == 3
    assert abs(r["every_sensor_before_sensor_qc_as_the_trainer_prints_it"] - 10.0) < 1e-9
