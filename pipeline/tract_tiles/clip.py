"""Cuts rings and lines at the sides of a box, in whole numbers (standard library only).

A cut puts a new point where a border crosses the box. That point is worked out
the same way whichever direction the border runs and whether it belongs to a
tract or to a county line, so in one tile neighbors still share every point and
county lines still lie exactly on tract borders.

Points are (x, y) tuples of ints; a box is (west, north, east, south).
"""


def crossing(a, b, axis, limit):
    """Where the segment a-b crosses x (axis 0) or y (axis 1) = limit, rounded."""
    if b < a:
        a, b = b, a       # the same point for both directions
    across, along = b[axis] - a[axis], b[1 - axis] - a[1 - axis]
    top = along * (limit - a[axis])
    if across < 0:
        top, across = -top, -across
    v = a[1 - axis] + (2 * top + across) // (2 * across)
    return (limit, v) if axis == 0 else (v, limit)


def sides(box):
    """The four cuts that leave the inside of a box: (axis, limit, keep the lower side)."""
    west, north, east, south = box
    return (0, west, False), (0, east, True), (1, north, False), (1, south, True)


def clip_ring(points, box):
    """The part of a ring inside the box (Sutherland-Hodgman); empty if there is none.

    `points` does not repeat its first point. Where the ring leaves the box and
    comes back, the result runs along the box's side, sometimes there and back
    again; cut.py tidies that up.
    """
    for axis, limit, lower in sides(box):
        if not points:
            break
        out = []
        a = points[-1]
        a_in = a[axis] <= limit if lower else a[axis] >= limit
        for b in points:
            b_in = b[axis] <= limit if lower else b[axis] >= limit
            if a_in != b_in:
                out.append(crossing(a, b, axis, limit))
            if b_in:
                out.append(b)
            a, a_in = b, b_in
        points = out
    points = without_repeats(points)
    while len(points) > 1 and points[0] == points[-1]:
        points.pop()
    return points


def clip_line(points, box):
    """The parts of a line inside the box: one list of points each, none if it stays outside."""
    parts = [points]
    for side in sides(box):
        parts = [kept for part in parts for kept in _one_side(part, *side)]
    parts = [without_repeats(part) for part in parts]
    return [part for part in parts if len(part) > 1]   # a line that only touches a side leaves a point


def _one_side(points, axis, limit, lower):
    """The parts of a line on one side of x or y = limit."""
    parts, part = [], []
    a = a_in = None
    for b in points:
        b_in = b[axis] <= limit if lower else b[axis] >= limit
        if a is not None and a_in != b_in:
            part.append(crossing(a, b, axis, limit))
            if a_in:                       # it leaves here; a later return starts a new part
                parts.append(part)
                part = []
        if b_in:
            part.append(b)
        a, a_in = b, b_in
    if part:
        parts.append(part)
    return parts


def without_repeats(points):
    """The same path without points that repeat the one before."""
    out = []
    for p in points:
        if not out or out[-1] != p:
            out.append(p)
    return out


def doubled_area(ring):
    """Twice the ring's area; positive when it runs clockwise on the map (y points down)."""
    total = 0
    ax, ay = ring[-1]
    for bx, by in ring:
        total += ax * by - bx * ay
        ax, ay = bx, by
    return total
