"""Cuts one zoom level into tiles."""
import numpy as np
import shapely

from .clip import clip_line, clip_ring, doubled_area
from .grid import BUFFER, EXTENT, tiles_over
from .mvt import LINE, POLYGON, draw, feature, layer

TRACTS, COUNTIES = "tracts", "counties"     # the layers' names


def cut(grid, geoids, lines):
    """{(x, y): tile} for every tile of the zoom that holds something.

    `grid` is a ZoomGrid and `lines` are the chains from counties.py. A tile also
    gets whatever lies within BUFFER steps of its sides.
    """
    tracts = [Tract(int(geoid), grid.rings(t)) for t, geoid in enumerate(geoids)]
    borders = [Border(edge, grid.line(chain)) for edge, chain in lines]
    tract_boxes = np.array([tract.box for tract in tracts])
    border_boxes = np.array([border.box for border in borders])

    columns, rows = tiles_over(grid.zoom, *grid.topo.xy.min(0).tolist(), *grid.topo.xy.max(0).tolist())
    tiles = {}
    for x in columns:
        for y in rows:
            left, top = x * EXTENT, y * EXTENT
            box = left - BUFFER, top - BUFFER, left + EXTENT + BUFFER, top + EXTENT + BUFFER
            shapes = [tracts[t].feature(box, (left, top)) for t in overlapping(tract_boxes, box)]
            counties = [borders[i].feature(box, (left, top)) for i in overlapping(border_boxes, box)]
            tile = (layer(TRACTS, list(filter(None, shapes)))
                    + layer(COUNTIES, list(filter(None, counties)), keys=["edge"], values=[0, 1]))
            if tile:
                tiles[x, y] = tile
    return tiles


def overlapping(boxes, box):
    """Which of the boxes overlap this one."""
    west, north, east, south = box
    return np.flatnonzero((boxes[:, 0] < east) & (boxes[:, 2] > west)
                          & (boxes[:, 1] < south) & (boxes[:, 3] > north)).tolist()


def box_around(xy):
    return (*xy.min(0).tolist(), *xy.max(0).tolist())


def points(xy):
    """Grid points as tuples, which clip.py works with."""
    return list(map(tuple, xy.tolist()))


class Tract:
    """One tract on the grid, ready to be cut for any tile."""

    def __init__(self, geoid, rings):
        self.geoid = geoid
        self.rings = [points(ring) for ring in rings]
        self.box = box_around(rings[0])

    def feature(self, box, corner):
        rings = self.cut(box)
        return feature(POLYGON, draw(rings, corner, close=True), feature_id=self.geoid) if rings else None

    def cut(self, box):
        """The part inside the box: rings, each outer one followed by its holes."""
        if self.box[0] >= box[0] and self.box[1] >= box[1] and self.box[2] <= box[2] and self.box[3] <= box[3]:
            return self.rings
        outer, *holes = [clip_ring(ring, box) for ring in self.rings]
        if len(outer) < 3 or doubled_area(outer) == 0:
            return []
        holes = [hole for hole in holes if len(hole) > 2 and doubled_area(hole) != 0]
        piece = shapely.Polygon(outer, holes)
        return [outer, *holes] if shapely.is_valid(piece) else untangle(piece)


def untangle(piece):
    """A cut tract that touches itself along the box's side, as separate proper polygons.

    Where a tract leaves the box and comes back, the cut leaves its parts strung
    together along the side, and a hole that was cut open lies against the side.
    The tile format allows neither.
    """
    proper = shapely.make_valid(piece, method="structure", keep_collapsed=False)
    rings = []
    for part in shapely.get_parts(shapely.orient_polygons(proper)):   # gives outer rings a positive area
        for ring in (part.exterior, *part.interiors):
            xy = shapely.get_coordinates(ring)[:-1]
            if (xy != np.rint(xy)).any():
                raise ValueError(f"a tract cut at {piece.bounds} crosses itself between grid points")
            rings.append(points(xy.astype(np.int64)))
    return rings


class Border:
    """A county line (edge 0) or the state's outline (edge 1) on the grid, ready to be cut for any tile."""

    def __init__(self, edge, xy):
        self.edge = edge
        self.points = points(xy)
        self.box = box_around(xy)
        self.low, self.high = np.minimum(xy[1:], xy[:-1]), np.maximum(xy[1:], xy[:-1])

    def feature(self, box, corner):
        parts = self.cut(box)
        # The layer has one key, "edge", and lists its values in order, so a value is its own place in the list.
        return feature(LINE, draw(parts, corner, close=False), tags=(0, self.edge)) if parts else None

    def cut(self, box):
        """The parts inside the box."""
        west, north, east, south = box
        # Only the stretches near the box: the outline is too long to walk along for every tile.
        near = np.flatnonzero((self.low[:, 0] <= east) & (self.high[:, 0] >= west)
                              & (self.low[:, 1] <= south) & (self.high[:, 1] >= north))
        if not len(near):
            return []
        stretches = np.split(near, np.flatnonzero(np.diff(near) > 1) + 1)
        parts = [part for s in stretches for part in clip_line(self.points[s[0]:s[-1] + 2], box)]
        # A closed line begins and ends at the same point. If that point is in the
        # box, the last part leads on into the first.
        start = self.points[0]
        if start == self.points[-1] and len(parts) > 1 and parts[0][0] == start == parts[-1][-1]:
            parts[0] = parts.pop() + parts[0][1:]
        return parts
