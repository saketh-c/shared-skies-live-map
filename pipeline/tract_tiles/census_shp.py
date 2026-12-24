"""Reads the Census Bureau's tract shapefile out of its zip (standard library + numpy)."""
import struct
import zipfile
from pathlib import Path

import numpy as np

from .grid import shoelace

POLYGON_TYPES = (5, 15, 25)   # plain, with heights, with measures: the rings are stored alike


def read_dbf(data):
    """The attribute table: one dict of strings per record."""
    count, header, width = struct.unpack("<IHH", data[4:12])
    fields, at = [], 32
    while data[at] != 0x0D:
        fields.append((data[at:at + 11].split(b"\0")[0].decode("ascii"), data[at + 16]))
        at += 32
    rows = []
    for i in range(count):
        at = header + i * width + 1   # a record starts with a one-byte "deleted" mark
        row = {}
        for name, length in fields:
            row[name] = data[at:at + length].decode("utf-8").strip()
            at += length
        rows.append(row)
    return rows


def read_shp(data):
    """The shapes: each record's rings as arrays of lon, lat (first point repeated last)."""
    shapes, at = [], 100
    while at < len(data):
        words, = struct.unpack(">I", data[at + 4:at + 8])
        body = at + 8
        kind, = struct.unpack("<I", data[body:body + 4])
        if kind not in POLYGON_TYPES:
            raise ValueError(f"shape type {kind} is not a polygon")
        parts, points = struct.unpack("<II", data[body + 36:body + 44])
        xy_at = body + 44 + 4 * parts
        starts = [*struct.unpack(f"<{parts}I", data[body + 44:xy_at]), points]
        xy = np.frombuffer(data, "<f8", 2 * points, xy_at).reshape(-1, 2)
        shapes.append([xy[a:b] for a, b in zip(starts, starts[1:])])
        at = body + 2 * words
    return shapes


def read_tracts(path):
    """(GEOIDs in order, each tract's rings with the outer one first)."""
    with zipfile.ZipFile(path) as z:
        names = {Path(n).suffix: n for n in z.namelist()}
        rows, shapes = read_dbf(z.read(names[".dbf"])), read_shp(z.read(names[".shp"]))
    if len(rows) != len(shapes):
        raise ValueError(f"{len(rows)} names for {len(shapes)} shapes")
    tracts = {}
    for row, rings in zip(rows, shapes):
        # In a shapefile an outer ring runs clockwise, a hole the other way. In
        # degrees y points up, so clockwise comes out negative.
        outer = [ring for ring in rings if shoelace(ring) < 0]
        holes = [ring for ring in rings if shoelace(ring) > 0]
        if len(outer) != 1:
            raise ValueError(f"tract {row['GEOID']} has {len(outer)} outer rings; the build expects one")
        tracts[row["GEOID"]] = outer + holes
    if len(tracts) != len(rows):
        raise ValueError("a tract is listed twice")
    geoids = sorted(tracts)
    return geoids, [tracts[geoid] for geoid in geoids]
