"""The list of Texas places behind the search box (frontend/src/data/places.json)."""
import json
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "frontend" / "src" / "data" / "places.json"
PLACES = json.loads(DATA.read_text(encoding="utf-8"))


def test_every_row_is_complete_and_in_texas():
    counties, cities, zips = PLACES["counties"], PLACES["cities"], PLACES["zips"]
    assert len(counties) == 254
    rows = ([c[1:] for c in counties] + [c[3:] for c in cities] + [z[3:] for z in zips])
    for lat, lon, west, south, east, north in rows:
        assert 25.8 < lat < 36.6 and -106.7 < lon < -93.4
        assert west <= 0 <= east and south <= 0 <= north
        assert west < east and south < north
    assert all(0 <= c[1] < len(counties) and c[2] in (0, 1) for c in cities)
    assert all(-1 <= z[1] < len(cities) and 0 <= z[2] < len(counties) for z in zips)
    codes = [z[0] for z in zips]
    assert codes == sorted(set(codes)) and all(len(z) == 5 and z.isdigit() for z in codes)


def test_big_cities_come_first_and_known_places_are_right():
    names = [c[0] for c in PLACES["cities"]]
    assert {"Houston", "San Antonio", "Dallas", "Austin", "Fort Worth"} == set(names[:5])
    dallas = PLACES["cities"][names.index("Dallas")]
    assert abs(dallas[3] - 32.78) < 0.02 and abs(dallas[4] + 96.80) < 0.02
    assert PLACES["counties"][dallas[1]][0] == "Dallas"
    by_code = {z[0]: z for z in PLACES["zips"]}
    assert names[by_code["75201"][1]] == "Dallas" and names[by_code["78701"][1]] == "Austin"


def test_towns_that_only_have_a_post_office_are_listed():
    names = [c[0] for c in PLACES["cities"]]
    assert names.count("Cypress") == 1 and names.index("Cypress") < 30
    assert {"Kingwood", "Porter", "New Caney", "Del Valle", "Hockley"} <= set(names)
    assert names[next(z for z in PLACES["zips"] if z[0] == "77429")[1]] == "Cypress"
