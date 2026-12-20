"""The AGU placement-figure check (pipeline/validation/placement_claims.py)."""
import pandas as pd
import pytest

from pipeline.validation import placement_claims as P


def test_coverage_counts_tracts_within_the_radius():
    qs = P._solver_module()
    lat0, lon0 = 30.0, -97.0
    deg_per_mile_lat = 1 / 69.0
    lk = pd.DataFrame({"lat": [lat0 + 5 * deg_per_mile_lat, lat0 + 9.5 * deg_per_mile_lat, lat0 + 11 * deg_per_mile_lat],
                       "lon": [lon0, lon0, lon0]})
    s = pd.DataFrame({"latitude": [lat0], "longitude": [lon0]})
    got = P.coverage(qs, lk, s)
    assert (got["sensors"], got["tracts"], got["covered"]) == (1, 3, 2)
    assert got["share_covered"] == pytest.approx(2 / 3)


def test_the_history_search_can_find_what_is_there():
    """A search that finds no 'qubit' only means something if it finds a word
    that is in the code: the annealer's class name."""
    h = P.history()
    assert h["control_the_annealer_class"]["commits_whose_code_adds_or_removes_it"] > 0
    assert h["control_the_annealer_class"]["code_files_with_it_now"] > 0
    assert set(h) == {"qubit", "approximation_ratio", "control_the_annealer_class"}
