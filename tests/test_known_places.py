"""The well-known places behind the search box (frontend/src/data/known_places.json)."""
import json
from collections import Counter
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "frontend" / "src" / "data"
KNOWN = json.loads((DATA / "known_places.json").read_text(encoding="utf-8"))
GROUPS = ("airports", "colleges", "hospitals")
ROWS = [row for group in GROUPS for row in KNOWN[group]]


def in_texas(lat, lon):
    """Whether a point is inside the outline of the state: a line from it to the east crosses it an odd number of times."""
    ring = json.loads((DATA / "texas_outline.json").read_text(encoding="utf-8"))["ring"]
    corners = list(zip(ring[::2], ring[1::2]))
    return sum((y1 > lat) != (y2 > lat) and lon < x1 + (lat - y1) * (x2 - x1) / (y2 - y1)
               for (x1, y1), (x2, y2) in zip(corners, corners[1:] + corners[:1])) % 2 == 1


def test_every_row_is_complete():
    assert set(KNOWN) == {"source", *GROUPS} and all(KNOWN[group] for group in GROUPS)
    for name, city, lat, lon, others in ROWS:
        assert lat == round(lat, 4) and lon == round(lon, 4), name
        texts = [name, city, *others]
        assert all(isinstance(text, str) and text == text.strip() != "" for text in texts), name
        assert not any("\u2014" in text for text in texts), name
        assert len({name, *others}) == 1 + len(others), name


def test_the_file_is_one_short_line():
    data = (DATA / "known_places.json").read_bytes()
    assert len(data) < 30_000 and data.count(b"\n") == 1 and data.endswith(b"\n")


def test_every_point_is_in_texas():
    assert [name for name, _, lat, lon, _ in ROWS if not in_texas(lat, lon)] == []
    assert not in_texas(35.47, -97.52) and not in_texas(29.95, -90.07)  # Oklahoma City, New Orleans


def test_every_city_is_a_known_place():
    cities = {row[0] for row in json.loads((DATA / "places.json").read_text(encoding="utf-8"))["cities"]}
    assert {city for _, city, *_ in ROWS} <= cities


def test_a_name_stands_for_one_place():
    assert len({(name, city) for name, city, *_ in ROWS}) == len(ROWS)
    times = Counter(text.casefold() for name, *_, others in ROWS for text in (name, *others))
    # In Houston and San Antonio, in Lubbock and El Paso, the university and its hospital.
    assert {text for text, n in times.items() if n > 1} == {"methodist hospital", "umc", "utmb"}


def test_the_biggest_come_first_and_known_positions_are_right():
    assert [KNOWN[group][0][0] for group in GROUPS] == [
        "Dallas Fort Worth International Airport", "Texas A&M University", "Houston Methodist Hospital"]
    points = {name: (city, lat, lon) for name, city, lat, lon, _ in ROWS}
    for name, city, lat, lon in [
        ("Dallas Fort Worth International Airport", "Dallas", 32.897, -97.040),
        ("Austin-Bergstrom International Airport", "Austin", 30.202, -97.667),
        ("William P. Hobby Airport", "Houston", 29.654, -95.277),
        ("University of Texas at Austin", "Austin", 30.284, -97.738),
        ("Rice University", "Houston", 29.718, -95.400),
        ("Southern Methodist University", "Dallas", 32.842, -96.784),
        ("MD Anderson Cancer Center", "Houston", 29.707, -95.397),
        ("Texas Children's Hospital", "Houston", 29.708, -95.402),
        ("Parkland Memorial Hospital", "Dallas", 32.812, -96.838),
    ]:
        assert points[name][0] == city
        assert abs(points[name][1] - lat) < 0.005 and abs(points[name][2] - lon) < 0.005, name
