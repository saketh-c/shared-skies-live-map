"""One zoom level: the tract borders on that zoom's grid, mended.

Rounding to the grid can pinch a narrow tract until it touches or crosses itself
or has no area left. Every such tract is mended by dropping a border point nearby
or moving one by a grid step (1/16 of a screen pixel). The tracts on both sides
of a border use the same points, so they keep fitting together, and once every
tract is a proper polygon again the state is covered exactly once.
"""
import re

import numpy as np
import shapely

from .grid import shoelace, step_bits, to_grid
from .topo import follow

MOVES = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1))
PLACE = re.compile(r"\[(-?[\d.]+) (-?[\d.]+)\]")    # where GEOS says a polygon goes wrong


class ZoomGrid:
    """The tracts of a topology as the tiles of one zoom draw them.

    Points and arcs are named as in topo.Topology; areas are in grid steps squared.
    """

    def __init__(self, levels, zoom):
        self.topo = topo = levels.topo
        self.zoom = zoom
        self.home = to_grid(topo.xy, zoom)      # where each point belongs
        self.xy = self.home.copy()              # where it is drawn
        self.arcs = [levels.arcs[level][i] for i, level in enumerate(levels.pick(zoom))]
        self.true_area = levels.area / 4.0 ** step_bits(zoom)
        self._tract_arcs = [sorted({i for chain in rings for i, _ in chain}) for rings in topo.rings]
        self._point_arcs = {}

        bad = self.broken(range(len(topo.rings)))
        self.mended = len(bad)
        if bad:
            for i, arc in enumerate(self.arcs):
                for p in arc.tolist():
                    self._point_arcs.setdefault(p, []).append(i)
            self._mend_all(bad)
            self._shuffle(bad)
        if bad:
            raise ValueError(f"zoom {zoom}: could not mend {len(bad)} tracts")

    # shapes -------------------------------------------------------------------
    def ring(self, chain):
        """The grid points around a ring of arcs, without its first point repeated."""
        xy = self.xy[follow(chain, self.arcs)]
        return xy[(xy != np.roll(xy, 1, axis=0)).any(1)]

    def line(self, chain):
        """The grid points along a chain of arcs, both ends included."""
        last, forward = chain[-1]
        xy = self.xy[np.append(follow(chain, self.arcs), self.arcs[last][-1 if forward else 0])]
        return xy[np.append(True, (xy[1:] != xy[:-1]).any(1))]

    def rings(self, tract):
        """A tract's outer ring and then its holes."""
        return [self.ring(chain) for chain in self.topo.rings[tract]]

    def polygon(self, tract):
        """The tract as a shapely polygon."""
        outer, *holes = self.rings(tract)
        return shapely.Polygon(outer, holes)

    def area(self, tract):
        return sum(map(signed_area, self.rings(tract)))

    def broken(self, tracts):
        """{tract: why} for those that are not proper polygons; None if it has no area or is inside out."""
        out = {}
        for t in tracts:
            rings = self.rings(t)
            outer, *holes = map(signed_area, rings)
            if outer <= 0 or outer + sum(holes) < 0.5 or any(hole >= 0 for hole in holes):
                out[t] = None
                continue
            polygon = shapely.Polygon(rings[0], rings[1:])
            if not shapely.is_valid(polygon):
                out[t] = shapely.is_valid_reason(polygon)
        return out

    # mending ------------------------------------------------------------------
    def _mend_all(self, bad, rounds=8):
        """One helpful edit at a time for each broken tract, until none helps any more."""
        for _ in range(rounds):
            if not any([t in bad and self._mend(t, bad) for t in list(bad)]):
                break

    def _mend(self, tract, bad):
        """An edit near the trouble that leaves fewer broken tracts and hardly changes any area."""
        points = np.unique(np.concatenate([self.arcs[i] for i in self._tract_arcs[tract]]))
        if bad[tract]:
            off = np.abs(self.xy[points] - place(bad[tract])).max(1)
            points = points[np.argsort(off, kind="stable")][:14]
        for p in points[:60].tolist():
            touched = self._tracts_at(p)
            broken_before = sum(t in bad for t in touched)
            limit = {t: max(self._area_error(t) + 2.0, 0.12 * self.true_area[t]) for t in touched}
            for edit in self._edits(p):
                undo = self._apply(p, edit)
                if undo is None:
                    continue
                now = self.broken(touched)
                if len(now) < broken_before and all(t in now or self._area_error(t) <= limit[t] for t in touched):
                    self._keep(touched, now, bad)
                    return True
                undo()
        return False

    def _shuffle(self, bad, tries=40000, reach=3):
        """Random edits around the tracts that are still broken.

        An edit stays if it leaves no more broken tracts than before and hardly
        worse areas, so the borders can wander until a tract comes free. A point
        stays within one grid step of where it belongs. The fixed seed makes
        every build the same.
        """
        rng = np.random.default_rng(1)
        pool, age = None, 0
        for _ in range(tries):
            if not bad:
                return
            if pool is None or age > 200:
                pool, age = self._points_near(list(bad)[rng.integers(len(bad))], bad, reach), 0
            age += 1
            p = int(pool[rng.integers(len(pool))])
            edits = self._edits(p)
            edit = edits[rng.integers(len(edits))]
            if edit and np.abs(self.xy[p] + edit - self.home[p]).max() > 1:
                continue
            touched = self._tracts_at(p)
            broken_before = sum(t in bad for t in touched)
            error_before = sum(map(self._area_error, touched))
            undo = self._apply(p, edit)
            if undo is None:
                continue
            now = self.broken(touched)
            if len(now) < broken_before:
                self._keep(touched, now, bad)
                pool = None
            elif len(now) == broken_before and sum(map(self._area_error, touched)) <= error_before + 1.5:
                self._keep(touched, now, bad)
            else:
                undo()

    def _points_near(self, tract, bad, reach):
        """Border points of a broken tract and its neighbors, close to the trouble."""
        if bad[tract]:
            trouble = place(bad[tract])[None]
        else:
            trouble = self.rings(tract)[0]
            if not len(trouble):       # all its points have fallen on one
                trouble = self.xy[self.arcs[self._tract_arcs[tract][0]]]
        around = {t for i in self._tract_arcs[tract] for t in self.topo.arc_owners[i]}
        points = np.unique(np.concatenate([self.arcs[i] for t in around for i in self._tract_arcs[t]]))
        off = np.abs(self.xy[points][:, None] - trouble[None]).max(2).min(1)
        return points[off <= reach]

    def _edits(self, point):
        """What may be done to a point: drop it (None), unless borders branch there, or move it."""
        return MOVES if self.topo.is_node[point] else (None, *MOVES)

    def _apply(self, point, edit):
        """Makes an edit and returns a function that takes it back; None if it cannot be made."""
        if edit is None:
            i = self._point_arcs[point][0]      # the only arc it is on
            arc = self.arcs[i]
            if arc[0] == arc[-1] and (point == arc[0] or len(arc) <= 4):
                return None                     # a closed arc needs its first point and three corners
            self.arcs[i] = arc[arc != point]
            return lambda: self.arcs.__setitem__(i, arc)
        old = self.xy[point].copy()
        self.xy[point] = old + edit
        return lambda: self.xy.__setitem__(point, old)

    def _keep(self, touched, now, bad):
        for t in touched:
            bad.pop(t, None)
        bad.update(now)

    def _tracts_at(self, point):
        return {t for i in self._point_arcs[point] for t in self.topo.arc_owners[i]}

    def _area_error(self, tract):
        return abs(self.area(tract) - self.true_area[tract])


def signed_area(ring):
    """Negative if the ring runs the wrong way round for an outer ring."""
    return shoelace(np.append(ring, ring[:1], axis=0)) / 2


def place(reason):
    """The spot GEOS names in its reason."""
    return np.array([float(v) for v in PLACE.search(reason).groups()])
