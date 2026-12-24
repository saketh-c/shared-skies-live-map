"""Checks a zoom level before it is written, and measures how far shapes differ."""
import json

import numpy as np
import shapely

from .grid import METERS_PER_STEP, project, unproject


def check_cover(tracts, name):
    """Raises unless the tracts are proper polygons that cover the state once: no gaps, no overlaps."""
    unsound = int((~shapely.is_valid(tracts) | (shapely.area(tracts) <= 0)).sum())
    if unsound:
        raise ValueError(f"{name}: {unsound} tracts are not proper polygons")
    if not shapely.coverage_is_valid(tracts):
        raise ValueError(f"{name}: neighbors do not share their borders exactly")
    state = shapely.coverage_union_all(tracts)
    parts = shapely.get_parts(state)
    holes = int(shapely.get_num_interior_rings(parts).sum())
    if len(parts) != 1 or holes:
        raise ValueError(f"{name}: the state comes out in {len(parts)} parts with {holes} holes")
    overlap = float(shapely.area(tracts).sum() - state.area)
    if overlap:
        raise ValueError(f"{name}: the tracts overlap by {overlap} square steps")


def read_geojson(path):
    """{GEOID: polygon in world coordinates} from the backend's tract file."""
    out = {}
    for f in json.loads(path.read_text())["features"]:
        if f["geometry"]["type"] != "Polygon":
            raise ValueError(f"tract {f['properties']['GEOID']} is a {f['geometry']['type']}")
        outer, *holes = [project(np.array(ring)) for ring in f["geometry"]["coordinates"]]
        out[f["properties"]["GEOID"]] = shapely.Polygon(outer, holes)
    return out


class OnTheGround:
    """Where the middle of every tract is and how much ground it covers.

    `step` is the size of the polygons' grid in world steps.
    """

    def __init__(self, polygons, step=1):
        middle = shapely.get_coordinates(shapely.centroid(polygons)) * step
        # Web Mercator stretches lengths by 1 / cos(latitude).
        self.scale = METERS_PER_STEP * np.cos(np.radians(unproject(middle)[:, 1]))
        self.middle = middle
        self.km2 = shapely.area(polygons) * (step * self.scale) ** 2 / 1e6


def print_differences(geoids, a, b, show=3):
    """The largest differences of `a` from `b`, both OnTheGround."""
    meters = np.hypot(*(a.middle - b.middle).T) * b.scale
    percent = 100 * (a.km2 / b.km2 - 1)
    for name, off, unit in (("middle", meters, "m"), ("area", percent, "%")):
        worst = np.argsort(-np.abs(off), kind="stable")[:show]
        print(f"  {name}: half within {np.median(np.abs(off)):.2f} {unit}, 99% within "
              f"{np.percentile(np.abs(off), 99):.2f} {unit}; largest "
              + ", ".join(f"{geoids[t]} {off[t]:.2f} {unit} ({b.km2[t]:.2f} km2)" for t in worst))
