# The list of Texas places

`python -m pipeline.place_list.build --sources FOLDER` writes `frontend/src/data/places.json`, from which the search box finds counties, cities and ZIP codes without asking a server. The page loads it when someone first touches the box. The build needs `numpy`, `pyshp` and `shapely`.

## Source files

All are public domain, from the U.S. Census Bureau or the U.S. Geological Survey (USGS). Put them in one folder, unopened:

- [tl_2026_48_place.zip](https://www2.census.gov/geo/tiger/TIGER2026/PLACE/tl_2026_48_place.zip): limits of cities and census-designated places
- [tl_2026_48_tract.zip](https://www2.census.gov/geo/tiger/TIGER2026/TRACT/tl_2026_48_tract.zip): census tracts
- [cb_2020_us_zcta520_500k.zip](https://www2.census.gov/geo/tiger/GENZ2020/shp/cb_2020_us_zcta520_500k.zip): ZIP code areas
- [tx2020.pl.zip](https://www2.census.gov/programs-surveys/decennial/2020/data/01-Redistricting_File--PL_94-171/Texas/tx2020.pl.zip): people in each census block
- [sub-est2025_48.csv](https://www2.census.gov/programs-surveys/popest/datasets/2020-2025/cities/totals/sub-est2025_48.csv): newest population estimates, for the order of the cities
- [DomesticNames_TX_Text.zip](https://prd-tnm.s3.amazonaws.com/StagedProducts/GeographicNames/DomesticNames/DomesticNames_TX_Text.zip): place names (GNIS) and their points
- [zbp23totals.zip](https://www2.census.gov/programs-surveys/cbp/datasets/2023/zbp23totals.zip): the post office city of each ZIP code

## Where the pin goes

- **City:** the GNIS point, normally the old town center. Where most residents live far from it, the middle of the residents (the constants `FAR` and `OUTSIDE` in `build.py`). Two lists in `build.py` hold the exceptions, which were chosen by hand from USGS map data on public buildings: `TOWN_HALL`, where the GNIS point is far from the town hall, the post office and the courthouse alike, and `OLD_CENTER`, where one of them is right at it.
- **County and ZIP code:** the middle of the residents.

Every point is in a census tract where people live, so that a search opens a tract with an estimate.

## Format

- `counties`: name, latitude, longitude, and the box to show
- `cities`, most people first: name, number of the county, kind (0 city, 1 census-designated place), latitude, longitude, box
- `zips`: ZIP code, number of the city or -1, number of the county, latitude, longitude, box

A box is west, south, east and north in hundredths of a degree from the point. `tests/test_place_list.py` checks the file.
