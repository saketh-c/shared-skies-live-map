"""The census tract tiles the map draws: frontend/public/tracts and their list,
frontend/src/data/tract_tiles.json, both built by pipeline/tract_tiles.

Every committed tile is read with the small decoder below, so these tests need
no Census file, no network and no geometry library. They check what the map
relies on: the listed tiles exist, every zoom draws every tract the backend has
an estimate for, tracts fit together without gaps or overlaps, county and state
lines run along tract borders, and each number is on the right shape.
"""
import gzip
import json
import math
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

from pipeline.tract_tiles.clip import clip_line, clip_ring

ROOT = Path(__file__).resolve().parents[1]
INDEX = json.loads((ROOT / "frontend/src/data/tract_tiles.json").read_text())
FOLDER = ROOT / "frontend/public/tracts" / INDEX["version"]
BACKEND_SHAPES = ROOT / "backend/static/texas_all_tracts.geojson"
ZOOMS = range(INDEX["minzoom"], INDEX["maxzoom"] + 1)
EXTENT, BUFFER = 8192, 64                 # a tile's width in grid steps, and what it holds past its sides
LOW, HIGH = -BUFFER, EXTENT + BUFFER
LINE, POLYGON = 2, 3
EQUATOR = 40_075_016.7                    # meters


# A decoder for https://github.com/mapbox/vector-tile-spec/tree/master/2.1 ----

def fields(data):
    """(field number, value) for each field of a message: whole numbers, or bytes for the rest."""
    at = 0

    def varint():
        nonlocal at
        value = shift = 0
        while True:
            byte = data[at]
            at += 1
            value |= (byte & 0x7F) << shift
            shift += 7
            if byte < 0x80:
                return value

    while at < len(data):
        key, value = varint(), varint()
        if key & 7 == 2:
            at += value
            value = data[at - value:at]
        else:
            assert key & 7 == 0, "a field of an unexpected type"
        yield key >> 3, value


def numbers(data):
    """A packed list of whole numbers."""
    raw = np.frombuffer(data, np.uint8)
    last = np.flatnonzero(raw < 0x80)
    first = np.append(0, last[:-1] + 1)
    shift = 7 * (np.arange(len(raw)) - np.repeat(first, last - first + 1))
    return np.add.reduceat((raw & 0x7F).astype(np.int64) << shift, first)


def paths(commands, kind):
    """The points of a feature's rings or lines, end to end, and how many each one has."""
    steps, lengths, at = [], [], 0
    while at < len(commands):
        assert commands[at] == (1 << 3) | 1, "a path starts with one move"
        count, command = divmod(int(commands[at + 3]), 8)
        assert command == 2 and count >= (2 if kind == POLYGON else 1), "then come its lines"
        end = at + 4 + 2 * count
        steps += [commands[at + 1:at + 3], commands[at + 4:end]]
        lengths.append(count + 1)
        if kind == POLYGON:
            assert commands[end] == (1 << 3) | 7, "a ring is closed"
            end += 1
        at = end
    steps = np.concatenate(steps)
    return np.cumsum(((steps >> 1) ^ -(steps & 1)).reshape(-1, 2), axis=0), lengths


class Layer:
    """One layer of a tile.

    ids, kinds, tags  one entry per feature
    xy                the points of all its rings or lines, end to end
    start             where each ring or line begins in xy, and at last the end
    owner             the feature each ring or line belongs to
    """

    def __init__(self, data):
        self.keys, self.values, self.ids, self.kinds, self.tags = [], [], [], [], []
        points, lengths, owner = [], [], []
        for field, value in fields(data):
            if field == 1:
                self.name = value.decode()
            elif field == 2:
                feature = dict(fields(value))
                self.ids.append(feature.get(1))
                self.tags.append(numbers(feature[2]).tolist() if 2 in feature else [])
                self.kinds.append(feature[3])
                xy, parts = paths(numbers(feature[4]), feature[3])
                owner += [len(points)] * len(parts)
                points.append(xy)
                lengths += parts
            elif field == 3:
                self.keys.append(value.decode())
            elif field == 4:
                self.values.append(dict(fields(value)))
            elif field == 5:
                self.extent = value
            elif field == 15:
                self.version = value
        self.xy, self.start, self.owner = np.concatenate(points), np.cumsum([0] + lengths), np.array(owner)

    def steps(self, closed):
        """(from, to, feature) for every step along its rings (closed) or lines."""
        feature = np.repeat(self.owner, np.diff(self.start))
        real = np.ones(len(self.xy), bool)
        real[self.start[1:] - 1] = closed         # a line's last point leads nowhere
        return self.xy[real], self.xy[following(self.start)][real], feature[real]


def following(start):
    """For rings that lie end to end, the place of the point after each point."""
    after = np.arange(1, start[-1] + 1)
    after[start[1:] - 1] = start[:-1]
    return after


@pytest.fixture(scope="module")
def tiles():
    """{(zoom, x, y): {layer name: Layer}} for every file in the folder."""
    out = {}
    for path in FOLDER.glob("*/*/*.pbf"):
        zoom, x, y = map(int, path.relative_to(FOLDER).with_suffix("").parts)
        layers = [Layer(data) for _, data in fields(gzip.decompress(path.read_bytes()))]
        out[zoom, x, y] = {layer.name: layer for layer in layers}
    return dict(sorted(out.items()))


# The list and the files ------------------------------------------------------

def test_list_facts():
    assert (INDEX["layer"], INDEX["county_layer"]) == ("tracts", "counties")
    assert (INDEX["minzoom"], INDEX["maxzoom"], INDEX["tracts"]) == (3, 10, 6896)
    assert INDEX["bounds"] == pytest.approx([-106.65, 25.84, -93.51, 36.50], abs=0.01)


def test_classic_map_has_the_shapes_the_backend_serves():
    assert (FOLDER / "tracts.json").read_bytes() == BACKEND_SHAPES.read_bytes()


def test_list_names_exactly_the_files_that_exist(tiles):
    listed = [(int(zoom), int(x), y) for zoom, columns in INDEX["tiles"].items()
              for x, runs in columns.items() for first, last in runs for y in range(first, last + 1)]
    assert sorted(listed) == list(tiles)
    assert {zoom for zoom, _, _ in listed} == set(ZOOMS)


def test_tiles_are_inside_the_bounds(tiles):
    """The map never asks for a tile outside the bounds, so none may lie there."""
    west, south, east, north = INDEX["bounds"]
    for zoom, x, y in tiles:
        (left, top), (right, bottom) = tile_position([[west, north], [east, south]], zoom)
        assert math.floor(left) <= x < math.ceil(right) and math.floor(top) <= y < math.ceil(bottom)


def test_files_are_gzip_without_a_name_or_time():
    """The map unpacks the files itself. Without a time in them, a rebuild gives the same bytes."""
    for path in FOLDER.glob("*/*/*.pbf"):
        assert path.read_bytes()[:8] == b"\x1f\x8b\x08\0\0\0\0\0", path


def test_tile_format(tiles):
    for at, layers in tiles.items():
        assert "tracts" in layers and set(layers) <= {"tracts", "counties"}, at
        for layer in layers.values():
            assert (layer.version, layer.extent) == (2, EXTENT), at
            assert LOW <= layer.xy.min() and layer.xy.max() <= HIGH, at
        tracts = layers["tracts"]
        assert set(tracts.kinds) == {POLYGON} and not any(tracts.tags), at
        assert tracts.ids == sorted(set(tracts.ids)), f"{at}: tracts must come once each and in order"
        if "counties" in layers:
            lines = layers["counties"]
            assert set(lines.kinds) == {LINE}, at
            assert lines.keys == ["edge"] and lines.values == [{5: 0}, {5: 1}], at
            assert all(tags in ([0, 0], [0, 1]) for tags in lines.tags), at


# How the shapes fit together -------------------------------------------------

SPAN = HIGH - LOW + 1                     # different values a coordinate can have
SQUARE = SPAN * SPAN                      # different points


def test_tracts_fit_together(tiles):
    """No gaps and no overlaps, by three facts about every tile.

    Every ring is a simple loop: it passes each of its points once, and no two
    borders cross. Outer rings run clockwise and holes the other way. And every
    step of a border belongs to two tracts, one going each way, or else to one
    tract at the edge of the state, where the state's outline has to follow it.
    """
    for at, layers in tiles.items():
        tracts = layers["tracts"]
        a, b, tract = tracts.steps(closed=True)
        ring = np.repeat(np.arange(len(tracts.owner)), np.diff(tracts.start))
        assert len(np.unique(ring * SQUARE + point_number(a))) == len(a), f"{at}: a ring touches itself"
        areas = np.add.reduceat(a[:, 0] * b[:, 1] - b[:, 0] * a[:, 1], tracts.start[:-1])
        outer = np.append(True, np.diff(tracts.owner) > 0)
        assert (areas != 0).all() and (areas[outer] > 0).all(), f"{at}: a ring runs the wrong way"
        assert (np.bincount(tracts.owner, weights=areas) > 0).all(), f"{at}: a tract has no area"

        inside = ~along_a_side(a, b)
        a, b = a[inside], b[inside]
        border, once, place, uses = np.unique(step_number(a, b), return_index=True, return_inverse=True,
                                              return_counts=True)
        assert crossings(a[once], b[once]) == 0, f"{at}: borders cross"
        ways = np.bincount(place, weights=np.where(point_number(a) < point_number(b), 1, -1))
        assert ((uses == 1) | ((uses == 2) & (ways == 0))).all(), f"{at}: tracts overlap along a border"
        assert set(border[uses == 1].tolist()) == set(line_steps(layers, edge=1)), (
            f"{at}: a gap between tracts, or an outline that is not the state's edge")


def test_county_lines_run_along_the_borders_between_counties(tiles):
    for at, layers in tiles.items():
        a, b, tract = layers["tracts"].steps(closed=True)
        inside = ~along_a_side(a, b)
        border = step_number(a, b)[inside]
        county = np.array(layers["tracts"].ids)[tract[inside]] // 10**6   # GEOID digits 1 to 5
        order = np.argsort(border, kind="stable")
        border, county = border[order], county[order]
        between = border[1:][(border[1:] == border[:-1]) & (county[1:] != county[:-1])]
        assert sorted(line_steps(layers, edge=0)) == between.tolist(), at
        outline = line_steps(layers, edge=1)
        assert len(outline) == len(set(outline)), f"{at}: the state's outline is drawn twice"


def test_lines_only_stop_where_borders_meet(tiles):
    """A line ends at a tile's side or where three or more lines meet, never in the middle of nowhere."""
    for at, layers in tiles.items():
        if "counties" not in layers:
            continue
        lines = layers["counties"]
        first, last = lines.xy[lines.start[:-1]], lines.xy[lines.start[1:] - 1]
        open_ended = (first != last).any(1)
        ends = np.concatenate([first[open_ended], last[open_ended]])
        ends = ends[((ends > LOW) & (ends < HIGH)).all(1)]
        a, b, _ = lines.steps(closed=False)
        meeting = Counter(point_number(np.concatenate([a, b])).tolist())
        assert all(meeting[p] >= 3 for p in point_number(ends).tolist()), at


def point_number(xy):
    """One number per point."""
    return (xy[:, 0] - LOW) * SPAN + xy[:, 1] - LOW


def step_number(a, b):
    """One number per step, the same in both directions."""
    a, b = point_number(a), point_number(b)
    return np.minimum(a, b) * SQUARE + np.maximum(a, b)


def along_a_side(a, b):
    """Steps along the line where a tile's contents were cut off. They are no borders."""
    return ((a == b) & ((a == LOW) | (a == HIGH))).any(1)


def line_steps(layers, edge):
    """The steps of a tile's county lines (edge 0) or of the state's outline (edge 1)."""
    if "counties" not in layers:
        return []
    a, b, line = layers["counties"].steps(closed=False)
    wanted = (np.array(layers["counties"].tags)[line, 1] == edge) & ~along_a_side(a, b)
    return step_number(a[wanted], b[wanted]).tolist()


def crossings(a, b):
    """How many pairs of different steps a-b meet anywhere but at a common end."""
    order = np.argsort(np.minimum(a[:, 0], b[:, 0]), kind="stable")
    a, b = a[order], b[order]
    low, high = np.minimum(a, b), np.maximum(a, b)
    # Pair each step with the later ones that start before it ends, from west to east.
    count = np.searchsorted(low[:, 0], high[:, 0], side="right") - np.arange(len(a)) - 1
    i = np.repeat(np.arange(len(a)), count)
    j = i + 1 + np.arange(len(i)) - np.repeat(np.cumsum(count) - count, count)
    near = (low[i, 1] <= high[j, 1]) & (low[j, 1] <= high[i, 1])
    i, j = i[near], j[near]

    def turn(p, q, r):
        """Which side of the line p-q the point r is on: -1, 0 or 1."""
        return np.sign((q[:, 0] - p[:, 0]) * (r[:, 1] - p[:, 1]) - (q[:, 1] - p[:, 1]) * (r[:, 0] - p[:, 0]))

    meet = ((turn(a[i], b[i], a[j]) * turn(a[i], b[i], b[j]) <= 0)
            & (turn(a[j], b[j], a[i]) * turn(a[j], b[j], b[i]) <= 0))
    for p, q in ((a, b), (b, a)):
        for r, s in ((a, b), (b, a)):
            # Two steps from the same point are fine unless one lies on the other.
            common = (p[i] == r[j]).all(1)
            u, v = q[i] - p[i], s[j] - r[j]
            onto = (u[:, 0] * v[:, 1] == u[:, 1] * v[:, 0]) & ((u * v).sum(1) > 0)
            meet[common] = onto[common]
    return int(meet.sum())


# Whether each number is on the right shape -----------------------------------

@pytest.fixture(scope="module")
def backend_tracts():
    """{GEOID: (area, middle, latitude)} from the file the backend serves; the whole world is 1 wide."""
    out = {}
    for f in json.loads(BACKEND_SHAPES.read_text())["features"]:
        rings = [np.array(ring[:-1]) for ring in f["geometry"]["coordinates"]]
        near = tile_position(rings[0][:1], 0)      # measured from here, to lose no precision
        outer, *holes = [m * np.sign(m[0]) for m in
                         (moments(tile_position(r, 0) - near, np.array([0, len(r)]))[0] for r in rings)]
        area, *at = outer - sum(holes)
        out[int(f["properties"]["GEOID"])] = area, near[0] + np.array(at) / area, rings[0][0][1]
    return out


def test_every_zoom_draws_the_tracts_the_backend_has(tiles, backend_tracts):
    for zoom in ZOOMS:
        drawn = {i for (z, _, _), layers in tiles.items() if z == zoom for i in layers["tracts"].ids}
        assert drawn == set(backend_tracts), f"zoom {zoom}"
    assert len(backend_tracts) == INDEX["tracts"]


@pytest.mark.parametrize("zoom", ZOOMS)
def test_every_tract_is_where_the_backend_has_it(tiles, backend_tracts, zoom):
    """The middle of every tract, put together from the parts that the tiles show.

    The two never match exactly: the backend's shapes are roughly simplified
    themselves, and a zoom's tiles leave out what is smaller than 4 grid steps.
    """
    drawn = drawn_tracts(tiles, zoom)
    for geoid, (area, middle, latitude) in backend_tracts.items():
        tile_width = EQUATOR * math.cos(math.radians(latitude)) / 2**zoom      # meters
        off = math.dist(drawn[geoid][1], middle * 2**zoom) * tile_width
        assert off < 60 + 4 * tile_width / EXTENT, f"tract {geoid} is {off:.0f} m off"
        if zoom == INDEX["maxzoom"]:
            assert drawn[geoid][0] == pytest.approx(area * 4**zoom, rel=0.2), f"tract {geoid}'s area"
    state = sum(area for area, _, _ in backend_tracts.values()) * 4**zoom
    assert sum(area for area, _ in drawn.values()) == pytest.approx(state, rel=0.001)


def tile_position(lonlat, zoom):
    """Degrees to tile columns and rows, with fractions."""
    lon, lat = np.asarray(lonlat, float).T
    return np.column_stack([lon + 180, 180 - np.degrees(np.arcsinh(np.tan(np.radians(lat))))]) / 360 * 2**zoom


def moments(xy, start):
    """[area, area * x, area * y] for each ring in xy, where x, y is the ring's middle."""
    (x, y), (x2, y2) = xy.T, xy[following(start)].T
    cross = x * y2 - x2 * y
    return np.add.reduceat(np.column_stack([cross / 2, (x + x2) * cross / 6, (y + y2) * cross / 6]), start[:-1])


def drawn_tracts(tiles, zoom):
    """{GEOID: (area, middle)}, counted in tiles, from what each tile shows between its sides."""
    totals = {}
    for (z, x, y), layers in tiles.items():
        if z != zoom:
            continue
        tracts = layers["tracts"]
        rings, geoids = [], []
        for ring, owner in zip(np.split(tracts.xy, tracts.start[1:-1]), tracts.owner):
            if ring.min() < 0 or ring.max() > EXTENT:
                ring = np.array(clip_ring(list(map(tuple, ring.tolist())), (0, 0, EXTENT, EXTENT)))
            if len(ring) > 2:
                rings.append(ring / EXTENT)
                geoids.append(tracts.ids[owner])
        if rings:
            parts = moments(np.concatenate(rings), np.cumsum([0] + [len(r) for r in rings]))
            parts[:, 1:] += parts[:, :1] * (x, y)
            for geoid, part in zip(geoids, parts):
                totals[geoid] = totals.get(geoid, 0) + part
    return {geoid: (area, (ax / area, ay / area)) for geoid, (area, ax, ay) in totals.items()}


# Cutting at a tile's sides ---------------------------------------------------

BOX = (0, 0, 10, 10)


@pytest.mark.parametrize("line, parts", [
    ([(1, 1), (2, 3), (9, 9)], [[(1, 1), (2, 3), (9, 9)]]),                       # all inside
    ([(5, 5), (15, 5), (15, 8), (5, 8)], [[(5, 5), (10, 5)], [(10, 8), (5, 8)]]),  # leaves and comes back
    ([(5, 5), (5, -3), (7, -3), (7, 5), (12, 5), (12, 6), (8, 6)],
     [[(5, 5), (5, 0)], [(7, 0), (7, 5), (10, 5)], [(10, 6), (8, 6)]]),           # twice, by two sides
    ([(-5, 5), (15, 5)], [[(0, 5), (10, 5)]]),                                    # right through
    ([(-5, -5), (15, 15)], [[(0, 0), (10, 10)]]),                                 # from corner to corner
    ([(-1, 9), (3, 13)], []),                                                     # past a corner, outside
    ([(-4, 8), (4, 16)], []),
    ([(-2, 6), (6, 14)], [[(0, 8), (2, 10)]]),                                    # across a corner, inside
    ([(-5, 0), (0, 5), (-5, 10)], []),                                            # touches a side
    ([(2, 10), (8, 10)], [[(2, 10), (8, 10)]]),                                   # along a side
    ([(20, 20), (30, 25)], []),                                                   # all outside
    ([(9, 1), (12, 2)], [[(9, 1), (10, 1)]]),                                     # cut between grid points
])
def test_clip_line(line, parts):
    assert clip_line(line, BOX) == parts
    # The other way round it is the same line.
    assert clip_line(line[::-1], BOX) == [part[::-1] for part in parts[::-1]]


def test_clip_line_keeps_what_is_inside():
    """Long random lines, compared with the exact length of each step's part inside the box."""
    rng = np.random.default_rng(0)
    box = (0, 0, 1000, 1000)
    for _ in range(200):
        line = list(map(tuple, rng.integers(-1500, 2500, (30, 2)).tolist()))
        parts = clip_line(line, box)
        assert all(0 <= v <= 1000 for part in parts for point in part for v in point)
        exact = sum(length_inside(a, b, box) for a, b in zip(line, line[1:]))
        kept = sum(math.dist(a, b) for part in parts for a, b in zip(part, part[1:]))
        assert kept == pytest.approx(exact, abs=2 * len(line))      # each cut is rounded to the grid
        assert clip_line(line[::-1], box) == [part[::-1] for part in parts[::-1]]


def test_cut_lines_follow_cut_tracts():
    """A county line and the tract beside it are cut at the same points."""
    rng = np.random.default_rng(0)
    box = (0, 0, 1000, 1000)
    for _ in range(200):
        ring = list(map(tuple, rng.integers(-1500, 2500, (12, 2)).tolist()))
        cut = clip_ring(ring, box)
        around = {frozenset(step) for step in zip(cut, cut[1:] + cut[:1])}
        for part in clip_line(ring + ring[:1], box):
            assert all(frozenset(step) in around for step in zip(part, part[1:]))


def length_inside(a, b, box):
    """How much of the step a-b lies inside a box (Liang-Barsky)."""
    enter, leave = 0.0, 1.0
    for axis in (0, 1):
        run = b[axis] - a[axis]
        if run == 0:
            if not box[axis] <= a[axis] <= box[axis + 2]:
                return 0.0
            continue
        one, two = sorted(((box[axis] - a[axis]) / run, (box[axis + 2] - a[axis]) / run))
        enter, leave = max(enter, one), min(leave, two)
    return max(0.0, leave - enter) * math.dist(a, b)
