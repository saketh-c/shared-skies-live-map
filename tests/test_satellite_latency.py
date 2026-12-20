"""The satellite latency measurement (pipeline/validation/satellite_latency.py):
the arithmetic on catalogue records, without the network."""
import pytest

from pipeline.validation import satellite_latency as S


def _granule(begin, inserted, ur="g"):
    return {"umm": {"GranuleUR": ur,
                    "TemporalExtent": {"RangeDateTime": {"BeginningDateTime": begin}},
                    "ProviderDates": [{"Type": "Update", "Date": "2030-01-01T00:00:00Z"},
                                      {"Type": "Insert", "Date": inserted}]}}


def test_hours_count_from_the_start_and_the_end_of_the_data_day():
    rows = S.latencies([
        _granule("2026-03-01T17:25:00.000Z", "2026-03-03T14:00:00.000Z", "a"),   # overpass time is ignored
        _granule("2026-03-02T00:00:00Z", "2026-03-02T23:00:00Z", "b"),
        {"umm": {"GranuleUR": "no insert date", "TemporalExtent": {"RangeDateTime": {"BeginningDateTime": "2026-03-01T00:00:00Z"}},
                 "ProviderDates": [{"Type": "Update", "Date": "2026-03-04T00:00:00Z"}]}},
    ])
    assert [r["granule"] for r in rows] == ["a", "b"]
    assert rows[0]["day"] == "2026-03-01"
    assert rows[0]["hours_after_day_start"] == pytest.approx(62.0)   # the Update date is not used
    assert rows[0]["hours_after_day_end"] == pytest.approx(38.0)
    assert rows[1]["hours_after_day_start"] == pytest.approx(23.0)
    s = S.summary([r["hours_after_day_start"] for r in rows])
    assert s["n"] == 2 and s["median"] == pytest.approx(42.5) and s["share_within_24h"] == 0.5
    assert s["min"] == pytest.approx(23.0) and s["max"] == pytest.approx(62.0)


def test_the_query_covers_texas_and_sends_no_identity():
    w, s, e, n = S.TEXAS_BBOX
    assert w < -106.5 and e > -93.6 and s < 25.9 and n > 36.4
    assert S.USER_AGENT == "validation-script/1.0"
