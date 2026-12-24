# Census tract tiles

Turns the Census Bureau's Texas tract file into the vector tiles the map draws.
It writes:

- `frontend/public/tracts/v1/{zoom}/{x}/{y}.pbf`: the tiles, zooms 3 to 10.
  Closer in, the map stretches the zoom 10 tiles. Version 1 has 996 tiles, 6.6 MB
  together; the largest is 170 KB.
- `frontend/src/data/tract_tiles.json`: the list of which tiles exist.

`frontend/public/tracts/v1/tracts.json` lies beside the tiles but is not built
here. It is a copy of `backend/static/texas_all_tracts.geojson` for the classic
map (`frontend/src/components/map/useTractShapes.js`), so that map does not have
to wait for a sleeping backend. If that file changes, copy it here again; a test
compares the two.

A tile is a gzip-compressed Mapbox Vector Tile (version 2.1), 8192 units wide
plus 64 units past each side. Its layers:

| Layer | Holds |
|---|---|
| `tracts` | One polygon per tract. Its feature id is the tract's GEOID as a number. |
| `counties` | The lines between counties (`edge` = 0) and the state's outer edge (`edge` = 1), in tiles that have any. |

## The Census file

U.S. Census Bureau, TIGER/Line 2026, census tracts of Texas (33 MB):
<https://www2.census.gov/geo/tiger/TIGER2026/TRACT/tl_2026_48_tract.zip>

SHA-256 of the copy used here:
`97b45e9ed5e4aebdf0925126546634032d06c44b4dc6f45249389058b1dd6312`

It lists the same 6,896 tracts as `backend/static/texas_all_tracts.geojson`, the
ones the backend has estimates for. The build stops if the two lists ever differ.

Two files that look like shortcuts do not work:

- The backend's own shapes were simplified one tract at a time, so neighbors no
  longer fit together. Side by side they leave about 71,000 small gaps.
- The Census Bureau's smaller `cb_` files leave out 11 or 12 tracts that are all
  water (editions 2020 to 2025).

## Rebuild the tiles

From the repo root, with `backend/requirements.txt` installed (the build needs
numpy and shapely):

```bash
curl -o /tmp/tl_2026_48_tract.zip https://www2.census.gov/geo/tiger/TIGER2026/TRACT/tl_2026_48_tract.zip
python -m pipeline.tract_tiles.build --census /tmp/tl_2026_48_tract.zip --out frontend/public/tracts/v1
python -m pytest tests/test_tract_tiles.py
```

The same file gives the same bytes again. (These were built with Python 3.12.2,
numpy 2.4.6 and shapely 2.1.2, which contains GEOS 3.13.1. Another version of
GEOS may simplify slightly differently.)

**If the shapes change, use a new folder.** Browsers keep the tiles for 30 days
(`frontend/vercel.json`), so new shapes under old names would mix with old ones.
Build with `--out frontend/public/tracts/v2`, add the same rule for `/tracts/v2/`
to `frontend/vercel.json`, and keep `v1` for a while for pages that are still open.
Move `tracts.json` along with them, and its address in `useTractShapes.js`.

## How it works

1. `census_shp.py` reads the shapes. `topo.py` stores every border that two
   tracts share once, so neighbors cannot come apart.
2. For each zoom, `lod.py` leaves out detail smaller than about a quarter of a
   screen pixel (an eighth at zoom 10, which gets stretched). Small tracts keep
   more, so that none vanishes.
3. `zoomgrid.py` rounds the borders to the zoom's grid and mends the few tracts
   that rounding breaks.
4. `counties.py` picks the county lines and the state's edge out of the same
   borders.
5. `cut.py` cuts everything into tiles, with the help of `clip.py` and `mvt.py`.

`build.py` runs these steps, and `grid.py` holds the projection and the numbers
they share. `checks.py` makes sure that at every zoom the tracts are proper
polygons that cover the state exactly once, with no gaps and no overlaps. Nothing
is written before every zoom has passed.
