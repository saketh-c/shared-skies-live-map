"""Levels of detail: the tract borders simplified at a ladder of tolerances.

GEOS simplifies all tracts together, so a border two tracts share stays one
border, and it never moves a place where borders branch. A corner goes when the
triangle it makes with its neighbors is smaller than the tolerance squared. Nearly
every border stays within the tolerance; a hair-thin spike can move several times
as far.
"""
import numpy as np
import shapely

from .grid import MAX_ZOOM, MIN_ZOOM, shoelace, step_bits, to_grid
from .topo import point_key, polygons

# In steps of the zoom's own grid; 16 steps are one screen pixel. Zoom 10 keeps
# more detail because the map stretches its tiles up to zoom 14.
TOLERANCE = {zoom: 4 for zoom in range(MIN_ZOOM, MAX_ZOOM)} | {MAX_ZOOM: 2}


class Levels:
    """The arcs of a topology at every tolerance, finest first, each twice the one before."""

    def __init__(self, topo):
        self.topo = topo
        # World steps: from one grid step at the closest zoom to the tolerance of the farthest.
        self.tolerances = [1 << step_bits(MAX_ZOOM)]
        while self.tolerances[-1] < TOLERANCE[MIN_ZOOM] << step_bits(MIN_ZOOM):
            self.tolerances.append(2 * self.tolerances[-1])
        tracts = polygons(topo, topo.arcs, topo.xy)
        self.area = shapely.area(tracts)
        self.arcs = []
        for tolerance in self.tolerances:
            # Starting from the level before, not from the full shapes, leaves out the same
            # points but for a handful, and is several times faster.
            tracts = shapely.coverage_simplify(tracts, tolerance)
            self.arcs.append(self._thinned(tracts))
        # Every tract's arcs in flat lists, for adding up areas.
        refs = [(t, i, 1 if forward else -1)
                for t, rings in enumerate(topo.rings) for chain in rings for i, forward in chain]
        self._ref_tract, self._ref_arc, self._ref_sign = np.array(refs).T

    def _thinned(self, tracts):
        """The arcs with only the points that the simplified tracts still have."""
        topo = self.topo
        left = np.rint(shapely.get_coordinates(tracts)).astype(np.int64)
        kept = np.isin(topo.keys, point_key(left))
        if not kept[topo.is_node].all():
            raise ValueError("simplifying moved a place where borders branch")
        out = []
        for arc in topo.arcs:
            if arc[0] == arc[-1] and not topo.is_node[arc[0]]:
                # A closed arc has no fixed ends, so its first point may be gone too.
                rest = arc[:-1][kept[arc[:-1]]]
                if len(rest) < 3:
                    raise ValueError("simplifying flattened a tract")
                out.append(np.append(rest, rest[0]))
            else:
                out.append(arc[kept[arc]])
        return out

    def pick(self, zoom):
        """The level to use for each arc at this zoom.

        Every arc starts at the zoom's tolerance. A tract whose area comes out
        wrong gets all its borders one level finer, again and again if need be,
        down to a tolerance of one grid step (detail finer than the grid only
        turns into stairs). This keeps small tracts from vanishing when the whole
        state is on the screen.
        """
        coarsest = self.tolerances.index(TOLERANCE[zoom] << step_bits(zoom))
        finest = self.tolerances.index(1 << step_bits(zoom))
        xy = to_grid(self.topo.xy, zoom)
        sums = np.array([[shoelace(xy[arc]) for arc in self.arcs[level]]
                         for level in range(finest, coarsest + 1)])
        true = self.area / 4.0 ** step_bits(zoom)
        every_arc = np.arange(len(self.topo.arcs))
        level = np.full(len(every_arc), coarsest)
        wanted = np.full(len(true), coarsest)
        while True:
            each = sums[level - finest, every_arc][self._ref_arc] * self._ref_sign
            area = np.bincount(self._ref_tract, weights=each) / 2
            off = np.abs(area - true)
            wrong = ((off > 0.10 * true) & (off > 4)) | (area < 0.5 * true) | (area < 0.5)
            wrong &= wanted > finest
            if not wrong.any():
                return level
            wanted[wrong] -= 1
            level = np.array([min(wanted[t] for t in owners) for owners in self.topo.arc_owners])
