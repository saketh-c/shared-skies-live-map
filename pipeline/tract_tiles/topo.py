"""The borders of the tracts, each stored once.

A border that two tracts share is one "arc", and both tracts refer to it.
Simplifying or moving an arc therefore changes both alike, so no gap or overlap
can open between them.
"""
import numpy as np
import shapely


def point_key(xy):
    """One number per point, so that points can be sorted and looked up."""
    return (xy[:, 0] << 32) | xy[:, 1]


class Topology:
    """How a set of polygons is put together from shared arcs.

    Built from one list of closed rings per tract (world coordinates, the outer
    ring first).

    xy          the distinct points; everything else names them by their number
    is_node     which points are places where borders branch
    arcs        arrays of point numbers, each running from one node to the next
    arc_owners  the tracts along each arc: two, or one on the state's outer edge
    rings       per tract, per ring, its chain of arcs: (arc, whether it runs forward)
    """

    def __init__(self, polygons):
        owner = [t for t, rings in enumerate(polygons) for _ in rings]
        rings = [ring[:-1] for rings in polygons for ring in rings]
        start = np.cumsum([0] + [len(r) for r in rings])
        self.keys, points = np.unique(point_key(np.concatenate(rings)), return_inverse=True)
        self.xy = np.column_stack([self.keys >> 32, self.keys & 0xFFFFFFFF])
        self.is_node = self._branching(points, start)

        self.arcs, self.arc_owners = [], []
        self.rings = [[] for _ in polygons]
        known = {}
        for t, a, b in zip(owner, start, start[1:]):
            self.rings[t].append([self._file(arc, t, known) for arc in self._split(points[a:b])])

    def _branching(self, points, start):
        """Points that do not have the same two neighbors in every ring they are on."""
        after = np.arange(1, len(points) + 1)
        after[start[1:] - 1] = start[:-1]
        before = np.arange(-1, len(points) - 1)
        before[start[:-1]] = start[1:] - 1
        order = np.argsort(points, kind="stable")
        low = np.minimum(points[before], points[after])[order]
        high = np.maximum(points[before], points[after])[order]
        same_point = points[order][1:] == points[order][:-1]
        is_node = np.zeros(len(self.keys), bool)
        is_node[points[order][1:][same_point & ((low[1:] != low[:-1]) | (high[1:] != high[:-1]))]] = True
        return is_node

    def _split(self, ring):
        """A ring cut at its nodes."""
        cuts = np.flatnonzero(self.is_node[ring])
        if len(cuts) == 0:
            # Nothing branches off: one closed arc. It starts at its lowest point
            # number, so the tract inside and the one around it describe the same arc.
            ring = np.roll(ring, -int(np.argmin(ring)))
            return [np.append(ring, ring[0])]
        twice = np.concatenate([ring, ring])
        return [twice[a:b + 1] for a, b in zip(cuts, np.append(cuts[1:], cuts[0] + len(ring)))]

    def _file(self, arc, tract, known):
        """Stores an arc unless its other tract already has; returns (arc number, runs forward)."""
        forward = bool((arc[0], arc[1]) <= (arc[-1], arc[-2]))
        if not forward:
            arc = arc[::-1]
        first_step = (int(arc[0]), int(arc[1]))
        i = known.setdefault(first_step, len(self.arcs))
        if i == len(self.arcs):
            self.arcs.append(arc)
            self.arc_owners.append([])
        elif not np.array_equal(self.arcs[i], arc):
            raise ValueError("two different borders start with the same step")
        self.arc_owners[i].append(tract)
        return i, forward


def follow(chain, arcs):
    """The points along a chain of arcs, without the last one (a ring's last point is its first)."""
    return np.concatenate([arcs[i][:-1] if forward else arcs[i][:0:-1] for i, forward in chain])


def polygons(topo, arcs, xy):
    """Every tract as a shapely polygon."""
    out = []
    for rings in topo.rings:
        outer, *holes = [xy[follow(chain, arcs)] for chain in rings]
        out.append(shapely.Polygon(outer, holes))
    return np.array(out)
