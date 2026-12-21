"""The ZIP index the hourly job and the Alerts tab both read (spec Phase 2)."""
import json

from alerts import config as C

ZI = json.loads((C.STATIC / "zip_index.json").read_text())


def test_every_zip_has_sensors_or_a_nearest_one_and_the_note_rule_holds():
    assert len(ZI["zips"]) == ZI["counts"]["zips"] > 0
    for z, d in ZI["zips"].items():
        assert len(z) == 5 and z.isdigit()
        assert d["uses_nearest"] == (not d["sensors"])
        assert d["distance_note"] == (d["uses_nearest"] and d["nearest"]["km"] > C.DISTANCE_NOTE_KM)
        for s in d["sensors"] + [d["nearest"]["sensor_index"]]:
            assert str(s) in ZI["sensors"]
        assert d["label"] == ("West Dallas" if z == "75212" else f"ZIP {z}")
        assert "\u2014" not in d["label"] + d["label_es"]


def test_no_zip_uses_a_sensor_that_failed_cleaning():
    excluded = {int(k) for k in ZI["counts"]["excluded_failed_cleaning"]}
    for d in ZI["zips"].values():
        assert not excluded & set(d["sensors"] + [d["nearest"]["sensor_index"]])
    assert not excluded & {int(k) for k in ZI["sensors"]}


def test_failed_cleaning_needs_rows_and_no_valid_hour_in_the_last_30_days():
    import numpy as np
    from alerts import zips as Z
    T, n = 40 * 24, 30 * 24
    a = np.full((T, 4), 5.0)
    b = a.copy()
    pm = np.full((T, 4), 7.0)
    pm[-n:, 1] = np.nan                                     # reports, but nothing valid: excluded
    a[-n:, 2] = b[-n:, 2] = pm[-n:, 2] = np.nan             # offline in the window: kept
    pm[-n:, 3] = np.nan
    pm[-5, 3] = 7.0                                         # one valid hour: kept
    P = {"a": a, "b": b, "pm": pm, "ids": np.array([11, 12, 13, 14])}
    assert Z.failed_cleaning(P) == {12: n}


def test_frontend_copy_is_identical():
    front = C.REPO / "frontend" / "src" / "data" / "alerts_zip_index.json"
    assert front.read_bytes() == (C.STATIC / "zip_index.json").read_bytes()
