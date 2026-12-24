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
- **Post office town:** as for a city. These are the towns that the Census Bureau does not count as places, such as Cypress and Kingwood: both a post office and a populated place in GNIS have the name. They are as large as the ZIP code areas of that post office.

Every point is in a census tract where people live, so that a search opens a tract with an estimate.

## Format

- `counties`: name, latitude, longitude, and the box to show
- `cities`, most people first: name, number of the county, kind (0 city, 1 census-designated place or post office town), latitude, longitude, box
- `zips`: ZIP code, number of the city or -1, number of the county, latitude, longitude, box

A box is west, south, east and north in hundredths of a degree from the point. `tests/test_place_list.py` checks the file.

## Well-known places

`python -m pipeline.place_list.known --sources FOLDER` writes `frontend/src/data/known_places.json`: the airports, colleges and hospitals of Texas that most people look up. The place search does not say how well known a place is, so the page finds these itself. This build needs `openpyxl` as well, and the finished `places.json`.

The source files are public domain too. Put them in one folder, unopened:

- [airports.csv](https://davidmegginson.github.io/ourairports-data/airports.csv): airports, their codes and points (OurAirports)
- [arp-cy2025-commercial-service-enplanements.xlsx](https://www.faa.gov/airports/planning_capacity/passenger_allcargo_stats/passenger/arp-cy2025-commercial-service-enplanements.xlsx): passengers of each airport with airline flights (Federal Aviation Administration)
- [HD2024.zip](https://nces.ed.gov/ipeds/datacenter/data/HD2024.zip): colleges and their points (IPEDS, National Center for Education Statistics)
- [DRVEF122024.zip](https://nces.ed.gov/ipeds/datacenter/data/DRVEF122024.zip): students of each college in a year (IPEDS)
- [Hospital_and_other.DATA.Q3_2026.csv](https://data.cms.gov/sites/default/files/2026-10/e5a8afbb-a1f4-4d3b-bdb9-3968e194da0e/Hospital_and_other.DATA.Q3_2026.csv): hospitals and their beds (Centers for Medicare & Medicaid Services)
- [usgs_colleges.json](https://carto.nationalmap.gov/arcgis/rest/services/structures/MapServer/21/query?where=state%3D%27TX%27&outFields=name&outSR=4326&f=geojson) and [usgs_hospitals.json](https://carto.nationalmap.gov/arcgis/rest/services/structures/MapServer/14/query?where=state%3D%27TX%27&outFields=name&outSR=4326&f=geojson): points of buildings in the National Map (USGS). Save the answers under these names.

What is in the list:

- **Airports:** those with airline flights according to both files. One that is too new for them is in `NEW` in `known.py`.
- **Colleges:** public and nonprofit ones with about 2,500 students or more (`STUDENTS`). Where the file only has the point of a district's office, the campuses are listed instead (`CAMPUSES`).
- **Hospitals:** general and children's hospitals with about 250 beds or more (`BEDS`). Chosen by hand: the children's hospitals of Corpus Christi and Lubbock, which are smaller, and the large hospitals of the Army and for veterans, whose beds the file does not count.

The tables in `known.py` hold what people call each place, by its number in the source: the name on the signs, and codes, initials and older names. The build stops when a table does not fit its file, for example because a new hospital is big enough.

An airport has its point at the terminal, read off USGS aerial images, because the airport's own point is mostly between the runways. Some terminals are in a census tract where nobody lives. Colleges have the point from IPEDS, campuses and hospitals the one from USGS. All were compared with the address in the Census Bureau's geocoder, or with aerial images where it does not know the address.

Each row is the name, the city (as in `places.json`), latitude, longitude and the other names. The biggest place of a group comes first: by passengers, students or beds. Hospitals or campuses that share a number in the source count for equal parts of it. `tests/test_known_places.py` checks the file.
