"""Shapes for the map of the Alerts tab: frontend/src/data/alerts_area.json.

    python -m alerts.map_area

People can sign up for alerts in the 95 ZIP codes of alerts/static/zip_index.json
(chosen by alerts/zips.py). When the Alerts tab opens, the map flies to that area,
draws a border around it, grays out everything outside it, and shows the ZIP borders
and labels inside it. This script writes the shapes for that. It uses the same Census
boundaries as alerts/zips.py (cached in alerts/data/geo/, downloaded if they are not
there) and needs shapely, so it runs offline; the web app only reads the file.

Every point is [lon, lat] with 5 decimals (about 1 m), every ring is closed, and the
document (see build) has:

* zips: each ZIP's whole 2020 Census ZCTA, also the part outside Dallas County,
  because a person anywhere in the ZIP can sign up. So the area is larger than the
  county, and its border is not the county line.
* outline: the outer border of all the ZIPs together, counter-clockwise.
* holes: places inside the outline that no listed ZIP covers, clockwise. The map grays
  them out too, because people live there and cannot sign up with their ZIP. There are
  two, both outside Dallas County: a detached part of ZIP 75087 in the city of Rowlett
  (Rockwall County; 1,171 people in the 2020 Census) and a detached part of ZIP 75165
  inside ZIP 75154 (Ellis County; 55 people). A gap smaller than MIN_HOLE_KM2 would be
  a sliver between two ZCTAs, not a place, and is left out.
* label: where to write the ZIP code. It is the point farthest from the borders of the
  ZIP's largest part (the center of the largest circle that fits inside).
* bounds: the west, south, east and north ends of the outline.

All the ZIPs are simplified together, so two neighbors keep exactly the same shared
border, and the outline is the union of the simplified ZIPs, so it runs exactly along
their borders. The file is written only if problems() finds nothing.

In the file each border is written once (see pack), which makes it a third of the size;
unpack() here and unpackArea() in frontend/src/components/map/mapData.js write the rings
out again.
"""
from __future__ import annotations

import gzip
import json
from itertools import pairwise

import numpy as np
import shapely
from shapely.geometry import Point, Polygon, mapping, shape

from . import config as C
from . import geo
from .zips import project

OUT = C.REPO / "frontend" / "src" / "data" / "alerts_area.json"
TOLERANCE_M = 12                # for shapely.coverage_simplify. It is not a distance: a point is dropped
                                # when the triangle it makes with its two neighbors is smaller than
                                # TOLERANCE_M squared, so most of the border moves much less (facts()
                                # prints how far) and a thin tip can lose more
DECIMALS = 5
UNIT = 10 ** DECIMALS           # the file counts in steps of 1 / UNIT degrees
MIN_HOLE_KM2 = 0.05
MAX_AREA_CHANGE = 0.01          # the share of its area a ZIP may gain or lose by simplifying
KM_PER_DEGREE = np.array(project(1.0, 1.0))     # of lon and of lat, in the flat local projection of zips.py


def to_km(geoms):
    """lon/lat -> the flat local plane, km."""
    return shapely.transform(geoms, lambda xy: xy * KM_PER_DEGREE)


def to_degrees(geoms):
    """The local plane -> lon/lat, rounded as in the file."""
    return shapely.transform(geoms, lambda xy: np.round(xy / KM_PER_DEGREE, DECIMALS))


def zip_index() -> dict:
    return json.loads((C.STATIC / "zip_index.json").read_text())


def boundaries() -> tuple[dict, object]:
    """{zip: its whole ZCTA} for the ZIPs of zip_index.json, and Dallas County, in local km."""
    county = geo.shapes(geo.counties(), "COUNTY")[C.OPERATING_COUNTY]
    zctas = geo.shapes(geo.zctas_near(county.bounds), "ZCTA5")
    return {z: to_km(zctas[z]) for z in sorted(zip_index()["zips"])}, to_km(county)


def simplify(polygons_km, tolerance_m: float = TOLERANCE_M):
    """Polygons that share borders, simplified together, in rounded lon/lat. A shared border has the
    same points in both neighbors before and after, so rounding moves both in the same way."""
    small = shapely.coverage_simplify(np.array(polygons_km), tolerance_m / 1000)
    return shapely.orient_polygons(shapely.remove_repeated_points(to_degrees(small)))


def outline_and_holes(polygons) -> tuple[list, list]:
    """The outer rings of all the polygons (lon/lat) together, and the rings of the gaps inside them
    that are large enough to be a place."""
    parts = shapely.get_parts(shapely.orient_polygons(shapely.coverage_union_all(polygons)))
    gaps = [ring for part in parts for ring in part.interiors]
    return [part.exterior for part in parts], [r for r in gaps if to_km(Polygon(r)).area >= MIN_HOLE_KM2]


def label_point(polygon) -> list[float]:
    """[lon, lat] of the point of the largest part (lon/lat) that is farthest from its borders."""
    largest = max(shapely.get_parts(to_km(polygon)), key=lambda part: part.area)
    circle = shapely.maximum_inscribed_circle(largest, tolerance=0.001)     # a line, center to border
    return list(to_degrees(shapely.get_point(circle, 0)).coords[0])


def build(zctas_km: dict, tolerance_m: float = TOLERANCE_M) -> dict:
    """The whole document. The outline, holes and labels come from the ZIP shapes as they are written
    (simplified and rounded), so they fit them exactly."""
    polygons = simplify(list(zctas_km.values()), tolerance_m)
    outline, holes = outline_and_holes(polygons)
    return {
        "written_by": "python -m alerts.map_area",
        "source": f"Census TIGERweb, 2020 Census ZIP Code Tabulation Areas of the {len(zctas_km)} ZIPs in "
                  f"alerts/static/zip_index.json, simplified together (shapely.coverage_simplify, "
                  f"tolerance {tolerance_m:g} m)",
        "bounds": shapely.total_bounds(outline).tolist(),
        "outline": [list(ring.coords) for ring in outline],
        "holes": [list(ring.coords) for ring in holes],
        "zips": [{"zip": z, "label": label_point(p), "geometry": mapping(p)}
                 for z, p in zip(zctas_km, polygons)],
    }


def polygons_of(geometry: dict) -> list:
    """The polygons of a GeoJSON Polygon or MultiPolygon, each a list of rings."""
    return [geometry["coordinates"]] if geometry["type"] == "Polygon" else list(geometry["coordinates"])


def pack(doc: dict) -> dict:
    """The document with each border written once.

    lines: the stretches between the points where a border goes from one neighbor to another, as whole
    numbers of 1 / UNIT degrees: the first point, then the step to each next one. A ring is a list of
    line numbers, one after the other; ~n (so -1 for 0) is line n backwards, which is how the ZIP on
    the other side has it.
    """
    def points(ring):
        return [(round(lon * UNIT), round(lat * UNIT)) for lon, lat in ring]
    owner = {segment: z["zip"] for z in doc["zips"] for polygon in polygons_of(z["geometry"]) for ring in polygon
             for segment in pairwise(points(ring))}
    lines, numbers = [], {}

    def refs(ring):
        p = points(ring)[:-1]
        n = len(p)
        sides = [(owner.get((p[i], p[(i + 1) % n])), owner.get((p[(i + 1) % n], p[i]))) for i in range(n)]
        cuts = [i for i in range(n) if sides[i] != sides[i - 1]] or [p.index(min(p))]
        out = []
        for a, b in zip(cuts, [*cuts[1:], cuts[0] + n]):
            line = tuple(p[i % n] for i in range(a, b + 1))
            if line[::-1] in numbers:
                out.append(~numbers[line[::-1]])
                continue
            if line not in numbers:
                numbers[line] = len(lines)
                lines.append([*line[0], *(step for s, t in pairwise(line) for step in (t[0] - s[0], t[1] - s[1]))])
            out.append(numbers[line])
        return out

    zips = [{"zip": z["zip"], "label": z["label"],
             "shape": [[refs(ring) for ring in polygon] for polygon in polygons_of(z["geometry"])]} for z in doc["zips"]]
    return {**{k: doc[k] for k in ("written_by", "source", "bounds")}, "outline": [refs(r) for r in doc["outline"]],
            "holes": [refs(r) for r in doc["holes"]], "lines": lines, "zips": zips}


def unpack(packed: dict) -> dict:
    """What pack() was given (a ring may start at another of its points)."""
    lines = [[(int(x) / UNIT, int(y) / UNIT) for x, y in np.cumsum(np.reshape(line, (-1, 2)), axis=0)]
             for line in packed["lines"]]

    def ring(refs):
        parts = [lines[r] if r >= 0 else lines[~r][::-1] for r in refs]
        return [list(p) for p in parts[0][:1] + [p for part in parts for p in part[1:]]]

    def geometry(shape_refs):
        polygons = [[ring(r) for r in polygon] for polygon in shape_refs]
        return ({"type": "Polygon", "coordinates": polygons[0]} if len(polygons) == 1
                else {"type": "MultiPolygon", "coordinates": polygons})

    return {**{k: packed[k] for k in ("written_by", "source", "bounds")},
            "outline": [ring(r) for r in packed["outline"]], "holes": [ring(r) for r in packed["holes"]],
            "zips": [{"zip": z["zip"], "label": z["label"], "geometry": geometry(z["shape"])} for z in packed["zips"]]}


def to_text(packed: dict) -> str:
    """Compact JSON with each line and ZIP on its own line, so a git diff shows what changed."""
    def dump(value):
        return json.dumps(value, separators=(",", ":"))

    def rows(key):
        return f'"{key}":[\n' + ",\n".join(dump(v) for v in packed[key]) + "\n]"
    head = {k: v for k, v in packed.items() if k not in ("lines", "zips")}
    return f'{dump(head)[:-1]},{rows("lines")},{rows("zips")}}}\n'


def shapes(doc: dict) -> dict:
    return {z["zip"]: shape(z["geometry"]) for z in doc["zips"]}


def area_changes(doc: dict, zctas_km: dict) -> dict:
    """{zip: change of its area by simplifying and rounding, as a share of the original}."""
    return {z: float(to_km(p).area / zctas_km[z].area - 1) for z, p in shapes(doc).items()}


def problems(doc: dict, zctas_km: dict) -> list[str]:
    """What is wrong with the shapes as they will be written (nothing, if the list is empty)."""
    index, polygons = zip_index(), shapes(doc)
    if [z["zip"] for z in doc["zips"]] != sorted(index["zips"]):
        return ["the ZIPs are not exactly those of zip_index.json"]
    out = [f"{z}: not a valid polygon" for z, p in polygons.items() if not p.is_valid]
    if not shapely.coverage_is_valid(list(polygons.values())):
        out.append("some ZIPs overlap, or do not share exactly the same border")
    out += [f"{z}: its area changed by {change:+.2%}" for z, change in area_changes(doc, zctas_km).items()
            if abs(change) > MAX_AREA_CHANGE]
    out += [f"{z['zip']}: its label is not inside it" for z in doc["zips"]
            if not polygons[z["zip"]].contains(Point(z["label"]))]
    for z, d in index["zips"].items():
        for s in d["sensors_inside"]:
            sensor = Point(index["sensors"][str(s)]["lon"], index["sensors"][str(s)]["lat"])
            if not polygons[z].covers(sensor):
                out.append(f"{z}: sensor {s} is {to_km(sensor).distance(to_km(polygons[z])) * 1000:.0f} m outside")
    return out


def border_moves_m(before_km, after_km, step_km: float = 0.01) -> np.ndarray:
    """Meters from points every 10 m along each ZIP's original border to its simplified border."""
    moves = []
    for a, b in zip(shapely.boundary(before_km), shapely.boundary(after_km)):
        shapely.prepare(b)
        points = shapely.points(shapely.get_coordinates(shapely.segmentize(a, step_km)))
        moves.append(shapely.distance(points, b) * 1000)
    return np.concatenate(moves)


def facts(doc: dict, zctas_km: dict, county_km) -> dict:
    """Numbers to read after a run. They are printed, not written to the file."""
    before, after = np.array(list(zctas_km.values())), to_km(np.array(list(shapes(doc).values())))
    worst = max(area_changes(doc, zctas_km).items(), key=lambda item: abs(item[1]))
    moved = border_moves_m(before, after)
    holes = [Polygon(ring) for ring in doc["holes"]]
    outside_km2 = {z: g.difference(county_km).area for z, g in zctas_km.items()}
    reach_km = {z: float(shapely.distance(shapely.points(shapely.get_coordinates(g)), county_km).max())
                for z, g in zctas_km.items()}
    return {
        "zips": len(after),
        "points_in_the_zip_borders": {"census": int(shapely.get_num_coordinates(before).sum()),
                                      "simplified": int(shapely.get_num_coordinates(after).sum())},
        "border_moved_m": {"median": round(float(np.median(moved)), 1),
                           "99_percent_within": round(float(np.percentile(moved, 99)), 1),
                           "most": round(float(moved.max()), 1)},
        "worst_area_change": f"{worst[0]} {worst[1]:+.2%}",
        "area_km2": {"census": round(float(shapely.area(before).sum()), 1),
                     "simplified": round(float(shapely.area(after).sum()), 1),
                     "dallas_county": round(county_km.area, 1),
                     "outside_dallas_county": round(sum(outside_km2.values()), 1)},
        "connected_pieces": len(doc["outline"]),
        "holes": [{"km2": round(to_km(h).area, 4),
                   "at_lat_lon": [round(v, 5) for v in h.representative_point().coords[0][::-1]]} for h in holes],
        "farthest_past_the_county_line": {z: f"{reach_km[z]:.1f} km, {outside_km2[z]:.1f} km2 outside"
                                          for z in sorted(reach_km, key=reach_km.get, reverse=True)[:8]},
    }


def main():
    zctas_km, county_km = boundaries()
    packed = pack(build(zctas_km))
    doc = unpack(packed)                # check what the page will read
    found = problems(doc, zctas_km)
    if found:
        raise SystemExit("nothing written:\n  " + "\n  ".join(found))
    print(json.dumps(facts(doc, zctas_km, county_km), indent=1))
    text = to_text(packed)
    OUT.write_text(text)
    print(f"wrote {OUT.relative_to(C.REPO)}: {len(text) / 1000:.0f} KB, "
          f"{len(gzip.compress(text.encode())) / 1000:.0f} KB gzipped")


if __name__ == "__main__":
    main()
