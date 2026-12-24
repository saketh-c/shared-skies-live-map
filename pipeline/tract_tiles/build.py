"""Builds the census tract vector tiles the map draws.

    python -m pipeline.tract_tiles.build --census tl_2026_48_tract.zip --out frontend/public/tracts/v1

Run it from the repo root; README.md says where the Census file comes from. It
writes the tiles, {out}/{zoom}/{x}/{y}.pbf (gzip-compressed vector tiles), and
frontend/src/data/tract_tiles.json, which tells the map which tiles exist.
Nothing is written unless every zoom covers the state exactly once, with no gaps
and no overlaps, and the tracts are the ones the backend has estimates for. The
same Census file gives the same bytes every time.
"""
import argparse
import gzip
import io
import json
import math
from pathlib import Path

import numpy as np

from .census_shp import read_tracts
from .checks import OnTheGround, check_cover, print_differences, read_geojson
from .counties import border_lines
from .cut import COUNTIES, TRACTS, cut
from .grid import MAX_ZOOM, MIN_ZOOM, project, step_bits, unproject
from .lod import Levels
from .topo import Topology, polygons
from .zoomgrid import ZoomGrid

ROOT = Path(__file__).resolve().parents[2]
BACKEND_SHAPES = ROOT / "backend" / "static" / "texas_all_tracts.geojson"
INDEX = ROOT / "frontend" / "src" / "data" / "tract_tiles.json"


def main():
    parser = argparse.ArgumentParser(prog="python -m pipeline.tract_tiles.build",
                                     description="Builds the census tract vector tiles the map draws.")
    parser.add_argument("--census", type=Path, required=True,
                        help="the Census Bureau's Texas tract file, tl_YYYY_48_tract.zip")
    parser.add_argument("--out", type=Path, required=True,
                        help="the folder for the tiles; its name is their version (v1)")
    parser.add_argument("--index", type=Path, default=INDEX,
                        help=f"the list of the tiles that exist (default: {INDEX.relative_to(ROOT)})")
    args = parser.parse_args()

    geoids, shapes = read_tracts(args.census)
    backend = read_geojson(BACKEND_SHAPES)
    if geoids != sorted(backend):
        raise SystemExit(f"{args.census.name} and {BACKEND_SHAPES.name} do not list the same tracts")
    topo = Topology([[project(ring) for ring in rings] for rings in shapes])
    census = polygons(topo, topo.arcs, topo.xy)
    check_cover(census, args.census.name)
    lines = border_lines(topo, [geoid[2:5] for geoid in geoids])
    levels = Levels(topo)

    tiles = {}
    print("zoom  tiles  all, KB  largest, KB  border points  tracts mended")
    for zoom in range(MIN_ZOOM, MAX_ZOOM + 1):
        grid = ZoomGrid(levels, zoom)
        drawn = np.array([grid.polygon(t) for t in range(len(geoids))])
        check_cover(drawn, f"zoom {zoom}")
        made = {(zoom, x, y): gzipped(tile) for (x, y), tile in cut(grid, geoids, lines).items()}
        tiles.update(made)
        sizes = [len(tile) / 1000 for tile in made.values()]
        print(f"{zoom:4}  {len(made):5}  {sum(sizes):7.1f}  {max(sizes):11.1f}"
              f"  {sum(map(len, grid.arcs)):13}  {grid.mended:13}", flush=True)

    write_tiles(args.out, tiles)
    args.index.write_text(index_text({
        "written_by": "python -m pipeline.tract_tiles.build",
        "source": f"U.S. Census Bureau, TIGER/Line, Texas census tracts ({args.census.name})",
        "version": args.out.name,
        "layer": TRACTS,
        "county_layer": COUNTIES,
        "minzoom": MIN_ZOOM,
        "maxzoom": MAX_ZOOM,
        "bounds": bounds(topo.xy),
        "tracts": len(geoids),
    }, tiles))
    print(f"wrote {len(tiles)} tiles ({sum(map(len, tiles.values())) / 1e6:.2f} MB) to {args.out}")
    print(f"wrote their list to {args.index}")

    # `drawn` is still the closest zoom.
    now, full = OnTheGround(drawn, 1 << step_bits(MAX_ZOOM)), OnTheGround(census)
    old = OnTheGround([backend[g] for g in geoids])
    print(f"zoom {MAX_ZOOM} compared with {BACKEND_SHAPES.name}:")
    print_differences(geoids, now, old)
    print(f"zoom {MAX_ZOOM} compared with the Census file:")
    print_differences(geoids, now, full)
    print(f"{BACKEND_SHAPES.name} compared with the Census file:")
    print_differences(geoids, old, full)


def gzipped(data):
    """gzip at its smallest, with no time or name inside, so a rebuild gives the same bytes."""
    out = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", compresslevel=9, fileobj=out, mtime=0) as f:
        f.write(data)
    return out.getvalue()


def write_tiles(out, tiles):
    """Writes the tiles and removes those an earlier build left that this one does not have."""
    for (zoom, x, y), data in tiles.items():
        path = out / str(zoom) / str(x) / f"{y}.pbf"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    for path in out.glob("*/*/*.pbf"):
        zoom, x, y = path.relative_to(out).with_suffix("").parts
        if (int(zoom), int(x), int(y)) not in tiles:
            path.unlink()


def bounds(xy):
    """West, south, east, north in degrees, rounded outward."""
    west, north = xy.min(0)
    east, south = xy.max(0)
    (w, n), (e, s) = unproject(np.array([[west, north], [east, south]])) * 1e6
    return [math.floor(w) / 1e6, math.floor(s) / 1e6, math.ceil(e) / 1e6, math.ceil(n) / 1e6]


def index_text(facts, tiles):
    """The list of tiles as JSON: under each zoom and x, the runs [first y, last y] that exist."""
    rows = {}
    for zoom, x, y in sorted(tiles):
        runs = rows.setdefault(zoom, {}).setdefault(x, [])
        if runs and runs[-1][1] == y - 1:
            runs[-1][1] = y
        else:
            runs.append([y, y])
    head = "".join(f' "{key}": {json.dumps(value)},\n' for key, value in facts.items())
    body = ",\n".join(f'  "{zoom}": {json.dumps(columns, separators=(",", ":"))}' for zoom, columns in rows.items())
    return f'{{\n{head} "tiles": {{\n{body}\n }}\n}}\n'


if __name__ == "__main__":
    main()
