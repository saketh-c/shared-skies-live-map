"""The shapes the map of the Alerts tab draws (alerts/map_area.py). These tests read the committed
file and alerts/static/zip_index.json: no network and no cached Census boundaries."""
import copy
import json
from collections import Counter

import numpy as np
import pytest
import shapely
from shapely.geometry import MultiPolygon, Point, Polygon, box, shape

from alerts import config as C
from alerts import map_area as M

TEXT = M.OUT.read_text()
PACKED = json.loads(TEXT)
AREA = M.unpack(PACKED)
INDEX = json.loads((C.STATIC / "zip_index.json").read_text())
ZIPS = {z["zip"]: shape(z["geometry"]) for z in AREA["zips"]}


def zip_rings() -> list:
    """Every ring of every ZIP, also those around the places cut out of a ZIP."""
    out = []
    for z in AREA["zips"]:
        coordinates = z["geometry"]["coordinates"]
        for part in [coordinates] if z["geometry"]["type"] == "Polygon" else coordinates:
            out += part
    return out


def segments(rings) -> list:
    return [(tuple(a), tuple(b)) for ring in rings for a, b in zip(ring, ring[1:])]


# ── The committed file ───────────────────────────────────────────────────────
def test_the_zips_are_exactly_the_ones_people_can_sign_up_with():
    """If this fails, zip_index.json changed: run python -m alerts.map_area."""
    assert [z["zip"] for z in AREA["zips"]] == sorted(INDEX["zips"])


def test_format():
    assert list(PACKED) == ["written_by", "source", "bounds", "outline", "holes", "lines", "zips"]
    assert list(AREA) == ["written_by", "source", "bounds", "outline", "holes", "zips"]
    assert M.to_text(PACKED) == TEXT
    assert "\u2014" not in TEXT
    assert f"tolerance {M.TOLERANCE_M:g} m)" in AREA["source"]         # written with today's setting
    rings = zip_rings() + AREA["outline"] + AREA["holes"]
    for ring in rings:
        assert len(ring) >= 4 and ring[0] == ring[-1]                 # closed
        assert all(a != b for a, b in zip(ring, ring[1:]))            # no point twice in a row
    points = np.array([p for ring in rings for p in ring] + [z["label"] for z in AREA["zips"]])
    assert (points == np.round(points, 5)).all()
    assert (points[:, 0] < -96).all() and (points[:, 1] > 32).all()   # [lon, lat], not [lat, lon]
    outline = np.array([p for ring in AREA["outline"] for p in ring])
    assert AREA["bounds"] == [*outline.min(axis=0), *outline.max(axis=0)]


def test_each_border_is_written_once():
    used = Counter(r if r >= 0 else ~r for z in PACKED["zips"] for polygon in z["shape"] for ring in polygon for r in ring)
    assert sorted(used) == list(range(len(PACKED["lines"])))          # every line belongs to a ZIP
    assert set(used.values()) == {1, 2}                               # to one, or to two neighbors
    edge = [r if r >= 0 else ~r for ring in PACKED["outline"] + PACKED["holes"] for r in ring]
    assert sorted(edge) == sorted(line for line, times in used.items() if times == 1)
    assert M.pack(AREA) == PACKED


def test_zips_are_valid_and_neighbors_share_exactly_the_same_border():
    assert all(p.is_valid for p in ZIPS.values())
    assert shapely.coverage_is_valid(list(ZIPS.values()))             # also: no overlaps
    for part in shapely.get_parts(list(ZIPS.values())):
        assert part.exterior.is_ccw and not any(ring.is_ccw for ring in part.interiors)


def test_outline_and_holes_run_exactly_along_the_zip_borders():
    """Every ring keeps its ZIP on the left, so two neighbors follow their shared border in opposite
    directions. The segments without such a partner are the border of the whole area."""
    borders = Counter(segments(zip_rings()))
    assert max(borders.values()) == 1
    alone = {(a, b) for a, b in borders if (b, a) not in borders}
    drawn = segments(AREA["outline"] + AREA["holes"])
    assert len(drawn) == len(set(drawn))
    # A difference here would be a gap smaller than MIN_HOLE_KM2, which the file leaves out. The
    # 95 ZIPs have none.
    assert set(drawn) == alone
    assert all(Polygon(ring).exterior.is_ccw for ring in AREA["outline"])
    assert not any(Polygon(ring).exterior.is_ccw for ring in AREA["holes"])


def test_the_area_is_one_piece_with_two_places_whose_zips_cannot_sign_up():
    """The points are the internal points of two inhabited 2020 Census blocks: 3001 in tract 403.01
    of Rockwall County (ZIP 75087, in Rowlett) and 1003 in tract 602.18 of Ellis County (ZIP 75165)."""
    assert len(AREA["outline"]) == 1
    assert not {"75087", "75165"} & set(INDEX["zips"])
    holes = [Polygon(ring) for ring in AREA["holes"]]
    assert len(holes) == 2
    for home in (Point(-96.50591, 32.91410), Point(-96.79944, 32.49275)):
        assert sum(hole.contains(home) for hole in holes) == 1
        assert not any(p.intersects(home) for p in ZIPS.values())
    assert all(M.to_km(hole).area >= M.MIN_HOLE_KM2 for hole in holes)


def test_each_label_is_inside_its_zip_and_as_far_from_the_borders_as_possible():
    for z in AREA["zips"]:
        part = max(shapely.get_parts(M.to_km(ZIPS[z["zip"]])), key=lambda p: p.area)
        label = M.to_km(Point(z["label"]))
        assert part.contains(label), z["zip"]
        west, south, east, north = part.bounds
        x, y = np.meshgrid(np.linspace(west, east, 40), np.linspace(south, north, 40))
        grid = shapely.points(x.ravel(), y.ravel())
        shapely.prepare(part)
        room = shapely.distance(grid[shapely.contains(part, grid)], part.boundary)
        assert room.max() <= label.distance(part.boundary) + 0.002, z["zip"]      # 2 m for rounding


def test_shapes_are_where_the_zip_index_says():
    """Each shape has the bounding box of its ZIP in the index (south, west, north, east) and holds
    the ZIP's Census internal point."""
    for z, d in INDEX["zips"].items():
        west, south, east, north = ZIPS[z].bounds
        assert np.abs(np.subtract([south, west, north, east], d["bbox"])).max() < 0.0003, z     # about 30 m
        assert ZIPS[z].contains(Point(d["center"][::-1])), z


def test_sensors_inside_a_zip_are_inside_its_simplified_shape():
    for z, d in INDEX["zips"].items():
        for s in d["sensors_inside"]:
            sensor = INDEX["sensors"][str(s)]
            assert ZIPS[z].covers(Point(sensor["lon"], sensor["lat"])), f"sensor {s} is outside {z}"


# ── The code that writes it (made-up shapes, in km) ──────────────────────────
def test_simplifying_keeps_one_shared_border():
    y = np.linspace(0, 3, 301)
    border = np.column_stack([1.5 + 0.040 * np.sin(40 * y), y])       # wiggles of 40 m: they stay, with fewer points
    west = Polygon([(0, 0), *border, (0, 3)])
    east = Polygon([(3, 3), *border[::-1], (3, 0)])
    a, b = M.simplify([west, east])
    assert shapely.coverage_is_valid([a, b])
    assert shapely.get_num_coordinates([a, b]).sum() < shapely.get_num_coordinates([west, east]).sum() / 2
    outline, holes = M.outline_and_holes([a, b])
    assert len(outline) == 1 and not holes


def test_a_sliver_is_left_out_of_the_holes_and_a_place_is_kept():
    sliver, place = box(0.5, 0.5, 0.7, 0.7), box(2.0, 2.0, 2.3, 2.2)                # 0.04 and 0.06 km²
    outline, holes = M.outline_and_holes([M.to_degrees(box(0, 0, 3, 3) - sliver - place)])
    assert len(outline) == 1 and len(holes) == 1
    assert M.to_km(Polygon(holes[0])).contains(place.centroid)


def test_the_label_goes_in_the_larger_part_of_a_zip_in_two_parts():
    lon, lat = M.label_point(M.to_degrees(MultiPolygon([box(0, 0, 1, 1), box(5, 5, 8, 8)])))
    assert M.to_km(Point(lon, lat)).distance(Point(6.5, 6.5)) < 0.003


def test_packing_keeps_every_point():
    """Three neighbors around one point, a ZIP inside another one, and one on its own in two parts."""
    around = box(0, 0, 2, 2) - box(0.5, 0.5, 1, 1)
    polygons = {"1": around, "2": box(0.5, 0.5, 1, 1), "3": Polygon([(2, 0), (4, 0), (4, 1), (2, 1)]),
                "4": Polygon([(2, 1), (4, 1), (4, 2), (2, 2)]), "5": MultiPolygon([box(6, 0, 7, 1), box(6, 2, 7, 3)])}
    polygons["1"] = Polygon([(0, 0), (2, 0), (2, 1), (2, 2), (0, 2)], [around.interiors[0].coords])
    ready = shapely.orient_polygons(M.to_degrees(np.array(list(polygons.values()))))
    outline, holes = M.outline_and_holes(ready)
    doc = {"written_by": "", "source": "", "bounds": [], "outline": [list(r.coords) for r in outline],
           "holes": [list(r.coords) for r in holes],
           "zips": [{"zip": z, "label": [0, 0], "geometry": shapely.geometry.mapping(p)} for z, p in zip(polygons, ready)]}
    packed = M.pack(doc)
    again = M.unpack(json.loads(M.to_text(packed)))
    for before, after in zip(doc["zips"], again["zips"]):
        assert before["zip"] == after["zip"] and before["geometry"]["type"] == after["geometry"]["type"]
        assert shape(before["geometry"]).normalize() == shape(after["geometry"]).normalize()
    assert {Polygon(r).normalize() for r in again["outline"]} == {Polygon(r).normalize() for r in doc["outline"]}
    # The borders 1-2, 1-3, 1-4 and 3-4, the outer edges of 1, 3 and 4, and the two parts of 5.
    assert len(packed["lines"]) == 9


def test_nothing_is_written_when_there_is_a_problem(monkeypatch, tmp_path):
    out = tmp_path / "alerts_area.json"
    monkeypatch.setattr(M, "OUT", out)
    monkeypatch.setattr(M, "boundaries", lambda: ({z: M.to_km(p) for z, p in ZIPS.items()}, box(0, 0, 1, 1)))
    monkeypatch.setattr(M, "problems", lambda doc, zctas_km: ["something is wrong"])
    with pytest.raises(SystemExit, match="something is wrong"):
        M.main()
    assert not out.exists()


def test_problems_are_found_before_anything_is_written():
    """The committed shapes stand in for the Census ones here, so the file itself has no problems."""
    zctas_km = {z: M.to_km(p) for z, p in ZIPS.items()}
    assert M.problems(AREA, zctas_km) == []

    one_missing = {**AREA, "zips": AREA["zips"][1:]}
    assert M.problems(one_missing, zctas_km) == ["the ZIPs are not exactly those of zip_index.json"]

    wrong_shape = copy.deepcopy(AREA)
    z = next(z for z in wrong_shape["zips"] if INDEX["zips"][z["zip"]]["sensors_inside"])
    z["geometry"] = wrong_shape["zips"][-1]["geometry"]               # another ZIP's shape
    found = " / ".join(M.problems(wrong_shape, zctas_km))
    for words in ("overlap", f"{z['zip']}: its area changed", f"{z['zip']}: its label is not inside",
                  f"{z['zip']}: sensor"):
        assert words in found
