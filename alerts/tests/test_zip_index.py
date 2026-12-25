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
    always, not_clean = ZI["counts"]["excluded_failed_cleaning"], ZI["counts"]["excluded_failed_when_not_clean"]
    assert not set(always) & set(not_clean)
    for v in not_clean.values():
        assert v["hours_not_clean"] >= C.NOT_CLEAN_MIN_HOURS and 2 * v["hours_passed"] < v["hours_not_clean"]
    excluded = {int(k) for k in [*always, *not_clean]}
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


def channels(T: int, *pairs) -> dict:
    """A history panel of T hours. Each pair is one sensor's (channel A, channel B), each a number or T values;
    the corrected values come from the real cleaning rules."""
    import numpy as np
    import pandas as pd
    from alerts import features as F
    a, b = (np.column_stack([np.broadcast_to(np.asarray(p[i], dtype=float), (T,)) for p in pairs]) for i in (0, 1))
    pm = F.clean_and_correct(a, b, np.full(a.shape, 50.0), np.nan)["pm"]
    return {"a": a, "b": b, "pm": pm, "ids": np.arange(11, 11 + len(pairs)),
            "times": pd.date_range("2026-01-01", periods=T, freq="h", tz="UTC")}


def test_a_sensor_with_a_broken_channel_is_found_although_it_passes_in_clean_air():
    import numpy as np
    from alerts import zips as Z
    T, n = 40 * 24, C.NOT_CLEAN_DAYS * 24

    def air(hours, dirty=20.0, before=False):
        """4 µg/m³, and `dirty` in the last (before=True: the ones before the judged days) `hours` hours."""
        x = np.full(T, 4.0)
        end = T - n if before else T
        x[end - hours:end] = dirty
        return x
    half = np.where(np.arange(T) % 2 == 0, air(60), 0.0)
    P = channels(T,
                 (air(100), air(100)),                  # 11: both channels work
                 (air(100), 0.0),                       # 12: channel B is dead
                 (np.nan, air(100)),                    # 13: channel A is missing
                 (air(C.NOT_CLEAN_MIN_HOURS), 0.0),     # 14: just enough hours to judge
                 (air(C.NOT_CLEAN_MIN_HOURS - 1), 0.0),  # 15: one too few
                 (air(200, before=True), 0.0),          # 16: the air was not clean only before the judged days
                 (air(60), half),                       # 17: half of the hours pass
                 (4.0, 0.0),                            # 18: dead, but the air was always clean
                 (air(100, 9.9), 0.0))                  # 19: just below the limit
    assert np.isfinite(P["pm"][:200, 1]).all()          # in clean air the dead channel passes
    assert Z.failed_when_not_clean(P) == {12: (100, 0), 13: (100, 0), 14: (C.NOT_CLEAN_MIN_HOURS, 0)}
    half[-60:][half[-60:] > 0] = np.where(np.arange(30) < 1, 0.0, 20.0)      # one hour fewer: mostly fails
    assert Z.failed_when_not_clean(channels(T, (air(60), half))) == {11: (60, 29)}
    assert 13 in Z.failed_cleaning(P) and 12 not in Z.failed_cleaning(P)     # the older rule misses the dead channel


def test_build_leaves_out_both_kinds_of_broken_sensors(monkeypatch, tmp_path):
    """One square ZIP code with three sensors in it: the nearest one stuck, the next with a dead channel."""
    import numpy as np
    from alerts import geo
    from alerts import zips as Z
    box = {"type": "Polygon", "coordinates": [[[-97, 32.7], [-96.9, 32.7], [-96.9, 32.8], [-97, 32.8], [-97, 32.7]]]}
    from shapely.geometry import shape
    zcta = {"geometry": box, "properties": {"ZCTA5": "75299", "INTPTLON": "-96.95", "INTPTLAT": "32.75", "POP100": 1}}
    monkeypatch.setattr(geo, "counties", lambda: None)
    monkeypatch.setattr(geo, "shapes", lambda *a: {C.OPERATING_COUNTY: shape(box)})
    monkeypatch.setattr(geo, "zctas_near", lambda bounds: {"features": [zcta]})
    seen = "2026-02-10T00:00:00+00:00"
    sensors = [{"sensor_index": i, "lat": lat, "lon": -96.95, "county": "Dallas", "county_fips": C.OPERATING_COUNTY,
                "two_channel": True, "last_seen": 1770681600} for i, lat in ((11, 32.75), (12, 32.76), (13, 32.78))]
    (tmp_path / "sensors.json").write_text(json.dumps({"fetched_at_utc": seen, "sensors": sensors}))
    monkeypatch.setattr(C, "STATIC", tmp_path)
    T = 40 * 24
    dirty = np.where(np.arange(T) % 2 == 0, 20.0, 4.0)
    d = Z.build(channels(T, (5000.0, 5000.0), (dirty, 0.0), (dirty, dirty)))
    assert list(d["counts"]["excluded_failed_cleaning"]) == ["11"]
    assert d["counts"]["excluded_failed_when_not_clean"] == {
        "12": {"hours_not_clean": C.NOT_CLEAN_DAYS * 12, "hours_passed": 0}}
    assert d["zips"]["75299"]["sensors"] == [13] and d["zips"]["75299"]["nearest"]["sensor_index"] == 13


def test_the_rule_check_judges_each_date_by_the_days_before_it_only():
    import numpy as np
    from alerts import zips as Z
    month = 30 * 24
    T = 4 * month
    repaired = np.full(T, 20.0)
    repaired[:2 * month] = 0.0                          # channel B works from the third month on
    breaks = np.full(T, 20.0)
    breaks[2 * month:] = 0.0                            # channel B dies then
    P = channels(T, (20.0, 20.0), (20.0, repaired), (20.0, breaks), (4.0, 0.0), (5000.0, 5000.0))
    c = Z.rule_check(P)
    assert (c["dates"], c["first_date_local"], c["last_date_local"]) == (3, "2026-01-30", "2026-03-31")
    old, new = c["rules"]["every_hour_failed"], c["rules"]["both_rules"]
    # Dates: after month 1, 2 and 3. Sensor 14 has no such hour, so it never counts. The repaired sensor is left out
    # at dates 1 and 2 (at 2 it then passes), the one that breaks only at date 3 (at 2 nobody could know).
    assert new["left_out"] == 3 + 2 + 1 and new["kept"] == 3 + 1 + 2
    assert new["left_out_but_80_percent_passed"] == 1 and new["kept_but_mostly_failed"] == 1
    assert new["left_out_hours"] == 6 * month and new["left_out_passed"] == month
    assert new["left_out_share_passed"] == round(1 / 6, 4) and new["kept_share_passed"] == round(5 / 6, 4)
    # Always at 20 and 0, these channels fail every hour, so here the older rule finds the same sensors.
    assert old == new


def test_the_committed_rule_check_is_about_the_rule_in_use():
    c = json.loads((C.EVAL / "sensor_rule_check.json").read_text())
    assert (c["not_clean_cf1_ug_m3"], c["min_hours"], c["days_judged"]) == (
        C.NOT_CLEAN_CF1, C.NOT_CLEAN_MIN_HOURS, C.NOT_CLEAN_DAYS)
    old, new = c["rules"]["every_hour_failed"], c["rules"]["both_rules"]
    assert old["left_out"] + old["kept"] == new["left_out"] + new["kept"]
    assert new["kept_but_mostly_failed"] < old["kept_but_mostly_failed"]


def test_frontend_copy_is_identical():
    front = C.REPO / "frontend" / "src" / "data" / "alerts_zip_index.json"
    assert front.read_bytes() == (C.STATIC / "zip_index.json").read_bytes()
