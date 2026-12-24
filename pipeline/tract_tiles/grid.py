"""The whole-number grids the tiles are worked out on.

World coordinates are Web Mercator, the map's own projection, counted in steps of
1/2^31 of the way around the globe (1.9 cm at the equator), x to the east and y
to the south. A tile is 8192 steps wide at every zoom, so a zoom's grid is the
world grid with its last bits rounded off, and a border point lands on the same
spot in every tile that draws it.
"""
import numpy as np

WORLD_BITS = 31
WORLD = 1 << WORLD_BITS
METERS_PER_STEP = 2 * np.pi * 6378137.0 / WORLD   # a world step at the equator

EXTENT_BITS = 13
EXTENT = 1 << EXTENT_BITS     # a tile's width in steps; MapLibre works in 8192 itself
BUFFER = 64                   # steps drawn past each side, so a line on the edge keeps its full width
MIN_ZOOM, MAX_ZOOM = 3, 10    # closer in, the map stretches the zoom 10 tiles


def project(lonlat):
    """Degrees to world coordinates."""
    lon, lat = lonlat[:, 0], lonlat[:, 1]
    x = (lon + 180.0) / 360.0
    s = np.sin(np.radians(lat))
    y = 0.5 - np.log((1 + s) / (1 - s)) / (4 * np.pi)
    return np.column_stack([np.rint(x * WORLD), np.rint(y * WORLD)]).astype(np.int64)


def unproject(xy):
    """World coordinates to degrees."""
    lon = xy[:, 0] / WORLD * 360.0 - 180.0
    lat = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * xy[:, 1] / WORLD))))
    return np.column_stack([lon, lat])


def step_bits(zoom):
    """One step of this zoom's grid is 2 ** step_bits(zoom) world steps."""
    return WORLD_BITS - EXTENT_BITS - zoom


def to_grid(xy, zoom):
    """World coordinates rounded to a zoom's grid."""
    bits = step_bits(zoom)
    return (xy + (1 << (bits - 1))) >> bits


def tiles_over(zoom, west, north, east, south):
    """The columns and rows of the tiles that cover a box of world coordinates."""
    size = WORLD_BITS - zoom      # a tile is 2 ** size world steps wide
    return range(west >> size, -(-east >> size)), range(north >> size, -(-south >> size))


def shoelace(path):
    """Twice the area inside a closed path, or an open path's share of the ring it is part of.

    Positive when the ring runs clockwise on the map, where y points down.
    """
    x, y = path.T.astype(float)
    return float(np.sum(x[:-1] * y[1:] - x[1:] * y[:-1]))
