"""Builds the list of Texas places that the search box answers from, without a server.

    python -m pipeline.place_list.build --sources FOLDER

Run it from the repo root; README.md says where the seven source files come from.
They lie in FOLDER under the names they are published with. It writes
frontend/src/data/places.json: every county, city, town and ZIP code of Texas, each
with the point where the map puts its pin and the box the map shows around it. Nothing
is written unless every point is in a census tract where people live. The same
files give the same bytes every time.
"""
import argparse
import csv
import gzip
import io
import json
import math
import re
import unicodedata
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import shapefile
import shapely
from shapely.geometry import shape as to_shape

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "frontend" / "src" / "data" / "places.json"
SOURCE = ("U.S. Census Bureau and U.S. Geological Survey, public domain; "
          "pipeline/place_list/README.md lists the files")

PLACES = "tl_2026_48_place.zip"
TRACTS = "tl_2026_48_tract.zip"
ZIP_AREAS = "cb_2020_us_zcta520_500k.zip"
BLOCKS = "tx2020.pl.zip"
ESTIMATES = "sub-est2025_48.csv"
NAMES = "DomesticNames_TX_Text.zip"
POST_OFFICES = "zbp23totals.zip"

KM = 111.32                            # in a degree of latitude
AROUND_TEXAS = (-106.7, 25.8, -93.4, 36.6)
OUTSIDE = 2     # km that a GNIS point may lie outside its city's limits
FAR = 1.7       # a point that many times as far from the residents as their middle is not the center
POSTAL = 100    # km from a ZIP code; farther away it is another city with its post office's name

# Official names that hardly anybody uses.
KNOWN_AS = {"Town of Pecos": "Pecos", "Fort Cavazos": "Fort Hood"}

# Cities whose GNIS point is far from their town hall, post office and courthouse
# alike, or in the sea. They get the town hall. README.md says more about
# both lists.
TOWN_HALL = {
    "4827000": (32.7493, -97.3307),   # Fort Worth
    "4803000": (35.2068, -101.8310),  # Amarillo
    "4876000": (31.5588, -97.1295),   # Waco
    "4813024": (32.9763, -96.8891),   # Carrollton
    "4826232": (33.0336, -97.0606),   # Flower Mound
    "4848804": (29.6055, -95.5283),   # Missouri City
    "4872392": (29.3924, -94.9221),   # Texas City
    "4858820": (29.8704, -93.9338),   # Port Arthur
    "4816612": (32.9757, -96.9911),   # Coppell
    "4868636": (31.6495, -106.2846),  # Socorro
    "4841440": (29.6531, -95.0247),   # La Porte
    "4832312": (31.0666, -97.6647),   # Harker Heights
    "4819624": (29.6890, -95.1173),   # Deer Park
    "4876672": (32.8752, -97.2556),   # Watauga
    "4852212": (33.1018, -97.2331),   # Northlake
    "4825224": (33.1311, -96.6465),   # Fairview
    "4849068": (29.8571, -94.8666),   # Mont Belvieu
    "4833146": (29.5628, -98.6863),   # Helotes
    "4880224": (31.5078, -97.2292),   # Woodway
    "4875308": (34.1525, -99.2840),   # Vernon
    "4845012": (33.0935, -96.5942),   # Lucas
    "4879492": (32.7436, -97.6356),   # Willow Park
    "4803336": (32.6721, -97.6479),   # Annetta
    "4806200": (29.7224, -94.8539),   # Beach City
    "4854780": (26.2560, -98.2786),   # Palmhurst
    "4844308": (33.1707, -96.5467),   # Lowry Crossing
    "4873352": (32.2889, -96.1868),   # Tool
    "4869140": (26.1188, -97.1704),   # South Padre Island
    "4877620": (32.9832, -97.1755),   # Westlake
    "4858448": (30.1923, -95.0965),   # Plum Grove
    "4829408": (31.7152, -97.2327),   # Gholson
    "4822276": (32.9003, -95.9610),   # East Tawakoni
    "4871228": (30.5894, -98.4259),   # Sunrise Beach Village
    "4856276": (32.2922, -96.1095),   # Payne Springs
    "4871384": (28.9429, -95.2998),   # Surfside Beach (in the sea)
}

# Cities where most residents live far from the GNIS point (see FAR), but the town
# hall or the post office is right there. They keep it.
OLD_CENTER = {
    "4827876",  # Fulshear
    "4841212",  # Lancaster
    "4833560",  # Hidalgo
    "4856696",  # Penitas
    "4832720",  # Haslet
    "4838776",  # Kemah
    "4850920",  # New Fairview
    "4860356",  # Ralls
    "4853824",  # Old River-Winfree
    "4848324",  # Milam
    "4838800",  # Kempner
    "4875764",  # Von Ormy
    "4819924",  # Dennis
    "4850916",  # New Deal
    "4867964",  # Simonton
    "4856432",  # Peaster
    "4822192",  # Easton
    "4876924",  # Webberville
    "4863380",  # Ross
    "4821412",  # Driftwood
}


def main():
    parser = argparse.ArgumentParser(prog="python -m pipeline.place_list.build",
                                     description="Builds the list of Texas places the search box knows.")
    parser.add_argument("--sources", type=Path, required=True,
                        help="the folder with the seven source files that README.md lists")
    parser.add_argument("--out", type=Path, default=OUT,
                        help=f"the list (default: {OUT.relative_to(ROOT)})")
    args = parser.parse_args()

    texas = Texas(args.sources / TRACTS, args.sources / BLOCKS)
    settlements, areas = read_settlements(args.sources / NAMES), zip_areas(texas, args.sources)
    counties = list_counties(texas)
    cities = list_cities(texas, args.sources, settlements)
    towns = list_towns(texas, areas, cities, settlements)
    cities = sorted(cities + towns, key=lambda c: (-c["people"], c["name"], c["code"]))
    zips = list_zips(texas, areas, cities)
    number = {county["code"]: i for i, county in enumerate(counties)}
    data = json.dumps({
        "source": SOURCE,
        "counties": [[c["name"], *c["pin"], *c["box"]] for c in counties],
        "cities": [[c["name"], number[c["county"]], c["kind"], *c["pin"], *c["box"]] for c in cities],
        "zips": [[z["zip"], z["city"], number[z["county"]], *z["pin"], *z["box"]] for z in zips],
    }, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    args.out.write_bytes(data)

    print(f"{len(counties)} counties, {len(cities)} cities ({len(towns)} of them only post office towns), {len(zips)} ZIP codes")
    for center, n in Counter(c["center"] for c in cities).most_common():
        print(f"{n:5} cities have their point at {center}")
    print(f"{sum(z['city'] < 0 for z in zips):5} ZIP codes have no city")
    print(f"wrote {args.out} ({len(data):,} bytes, {len(gzip.compress(data, 9)):,} gzipped)")


class Texas:
    """The census tracts and census blocks of the state. A block has a number of people and a point inside it."""

    def __init__(self, tract_file, block_file):
        rows, shapes = read_shapes(tract_file)
        self.tract_codes = np.array([int(row["GEOID"]) for row in rows])
        self.tract_shapes = np.array(shapes)
        self.tract_tree = shapely.STRtree(shapes)
        self.shape = shapely.coverage_union_all(shapes)
        self.only_water = self.tract_codes // 10**4 % 100 == 99
        self.sea = shapely.union_all(self.tract_shapes[self.only_water])

        self.county_names, tracts, self.people, self.lat, self.lon = read_blocks(block_file)
        self.county = county_of(tracts)
        self.block_tree = shapely.STRtree(shapely.points(self.lon, self.lat))
        self.lived_in = set(np.unique(tracts[self.people > 0]).tolist())

    def blocks_in(self, shapes):
        """For each shape, the numbers of the blocks whose point is inside it."""
        shape, block = self.block_tree.query(shapes, predicate="contains")
        order = np.lexsort((block, shape))
        return np.split(block[order], np.searchsorted(shape[order], np.arange(1, len(shapes))))

    def pin(self, points, county=None):
        """The first point, to 3 decimals, that is in a tract where people live, and in the county if one is given."""
        for lat, lon in points:
            lat, lon = round(float(lat), 3), round(float(lon), 3)
            for t in self.tract_tree.query(shapely.Point(lon, lat), predicate="intersects"):
                tract = int(self.tract_codes[t])
                if tract in self.lived_in and county in (None, county_of(tract)):
                    return lat, lon
        raise SystemExit(f"no point in a tract where people live, last tried {lat}, {lon}")


class Residents:
    """The people of a county, city or ZIP code, by block. Where nobody lives, every block counts as one."""

    def __init__(self, texas, blocks):
        self.count = int(texas.people[blocks].sum())
        self.counties = set(texas.county[blocks].tolist())
        self.blocks = blocks[texas.people[blocks] > 0] if self.count else blocks
        self.weights = texas.people[self.blocks] if self.count else np.ones(len(blocks))
        self.lat, self.lon = texas.lat[self.blocks], texas.lon[self.blocks]
        self.county = int(np.bincount(texas.county[self.blocks], self.weights).argmax())
        self.middle = self.find_middle()

    def find_middle(self):
        """The point with the shortest way from all of them: the geometric median, by Weiszfeld's method."""
        lat, lon = np.average(self.lat, weights=self.weights), np.average(self.lon, weights=self.weights)
        for _ in range(80):
            pull = self.weights / np.maximum(self.km_from(lat, lon), .02)
            lat, lon = np.average(self.lat, weights=pull), np.average(self.lon, weights=pull)
        return lat, lon

    def km_from(self, lat, lon):
        """The distance of each block from a point."""
        return km_between(lat, lon, self.lat, self.lon)

    def mean_km_from(self, lat, lon):
        return np.average(self.km_from(lat, lon), weights=self.weights)

    def nearest_to(self, lat, lon):
        """The points of their blocks, the nearest one first."""
        order = np.argsort(self.km_from(lat, lon), kind="stable")
        return zip(self.lat[order], self.lon[order])


def list_counties(texas):
    """Every county by name. Its point is in the middle of its residents."""
    counties = []
    for code, name in sorted(texas.county_names.items(), key=lambda item: item[1].casefold()):
        residents = Residents(texas, np.flatnonzero(texas.county == code))
        pin = texas.pin(residents.nearest_to(*residents.middle), code)
        land = texas.tract_shapes[(county_of(texas.tract_codes) == code) & ~texas.only_water]
        counties.append({"code": code, "name": name, "pin": pin, "box": box(pin, shapely.total_bounds(land))})
    return counties


def list_cities(texas, sources, settlements):
    """Every incorporated place and every census-designated place."""
    rows, shapes = read_shapes(sources / PLACES)
    codes = [row["GEOID"] for row in rows]
    if missing := (TOWN_HALL.keys() | OLD_CENTER) - set(codes):
        raise SystemExit(f"{PLACES} has no {', '.join(sorted(missing))}; TOWN_HALL and OLD_CENTER name them")
    estimates, cities = read_estimates(sources / ESTIMATES), []
    for code, row, shape, blocks in zip(codes, rows, shapes, texas.blocks_in(shapes)):
        name = KNOWN_AS.get(row["NAME"], row["NAME"])
        residents = Residents(texas, blocks)
        if code in TOWN_HALL:
            at, center = TOWN_HALL[code], "the town hall"
        elif gnis := gnis_point(name, shape, residents, settlements, code in OLD_CENTER):
            at, center = gnis, "the GNIS point"
        else:
            at, center = next(residents.nearest_to(*residents.middle)), "the residents' middle"
        pin = texas.pin([at, *residents.nearest_to(*at)])
        cities.append({"name": name, "code": code, "kind": 0 if row["CLASSFP"].startswith("C") else 1,
                       "people": estimates.get(code, residents.count), "county": residents.county,
                       "blocks": blocks, "center": center, "pin": pin,
                       "box": box(pin, shapely.difference(shape, texas.sea).bounds)})
    return cities


def list_towns(texas, areas, cities, settlements):
    """The towns that the Census Bureau does not count as places, such as Cypress.

    Their name is the name of a post office and of a populated place in GNIS, and
    they are as large as the ZIP code areas of that post office.
    """
    known, parts = defaultdict(list), defaultdict(list)
    for city in cities:
        known[plain(city["name"])].append(city["pin"])
    for _, shape, blocks, postal_city, state in areas:
        if state == "TX" and texas.people[blocks].sum():
            parts[postal_city.title()].append((shape, blocks))
    towns = []
    for name, found in sorted(parts.items()):
        shape, blocks = shapely.union_all([s for s, _ in found]), np.concatenate([b for _, b in found])
        residents = Residents(texas, blocks)
        settlement = find_settlement(name, shape, residents, settlements)
        if not settlement or any(km_between(*residents.middle, *pin) <= POSTAL for pin in known[plain(name)]):
            continue
        at, center = gnis_point(name, shape, residents, settlements), "the GNIS point"
        if not at:
            at, center = next(residents.nearest_to(*residents.middle)), "the residents' middle"
        pin = texas.pin([at, *residents.nearest_to(*at)])
        towns.append({"name": settlement[0], "code": "", "kind": 1, "people": residents.count, "county": residents.county,
                      "blocks": blocks[:0], "center": center, "pin": pin,    # its people may live in a listed city
                      "box": box(pin, shapely.intersection(shape, texas.shape).bounds)})
    return towns


def find_settlement(name, shape, residents, settlements):
    """The name and the point in GNIS of a city, or None."""
    found = [(official != name, km_between(lat, lon, *residents.middle), official, lat, lon)
             for official, county, lat, lon in settlements[plain(name)]
             if county in residents.counties and km_outside(shape, lat, lon) <= OUTSIDE]
    return min(found)[2:] if found else None    # the one spelled the same, then the one nearest to the residents


def gnis_point(name, shape, residents, settlements, old_center=False):
    """The GNIS point of a city, or None if there is none or it is not the center of today's city."""
    settlement = find_settlement(name, shape, residents, settlements)
    if not settlement:
        return None
    _, lat, lon = settlement
    limit = FAR * max(residents.mean_km_from(*residents.middle), .1)
    return (lat, lon) if old_center or residents.mean_km_from(lat, lon) <= limit else None


def zip_areas(texas, sources):
    """Every ZIP code area with blocks in Texas: the code, the shape, the blocks, and the city and state of its post office."""
    rows, shapes = read_shapes(sources / ZIP_AREAS, AROUND_TEXAS)
    post_offices = read_post_offices(sources / POST_OFFICES)
    return [(row["ZCTA5CE20"], shape, blocks, *post_offices.get(row["ZCTA5CE20"], ("", "")))
            for row, shape, blocks in zip(rows, shapes, texas.blocks_in(shapes)) if len(blocks)]


def list_zips(texas, areas, cities):
    """Every ZIP code area that lies mostly in Texas, or has its post office and residents there."""
    city_of, named = np.full(len(texas.people), -1), defaultdict(list)
    for i, city in enumerate(cities):
        city_of[city["blocks"]] = i
        named[plain(city["name"])].append(i)

    zips = []
    for code, shape, blocks, postal_city, state in areas:
        residents = Residents(texas, blocks)
        in_texas = shapely.intersection(shape, texas.shape)
        if in_texas.area < shape.area / 2 and not (state == "TX" and residents.count):
            continue
        pin = texas.pin(residents.nearest_to(*residents.middle), residents.county)
        same_name = [(km_between(*pin, *cities[i]["pin"]), i) for i in named[plain(postal_city)]]
        zips.append({"zip": code, "county": residents.county, "pin": pin,
                     "city": zip_city(residents, city_of, [i for km, i in sorted(same_name) if km <= POSTAL]),
                     "box": box(pin, in_texas.bounds)})
    return sorted(zips, key=lambda z: z["zip"])


def zip_city(residents, city_of, postal):
    """The city a resident would name, by its number, or -1 if hardly any of them lives in one.

    It is the one where at least half of them live. In the suburbs there is often
    none; then it is the post office's city (Katy, Spring), if that is a place.
    """
    city = city_of[residents.blocks]
    people = np.bincount(city[city >= 0], residents.weights[city >= 0], minlength=1)
    largest = int(people.argmax())
    share = people[largest] / residents.weights.sum()
    if share < .5 and postal:
        return postal[0]
    return largest if share >= .1 else -1


def county_of(tracts):
    """The county number in the code of a tract, or of many."""
    return tracts // 10**6 % 1000


def km_between(lat, lon, lats, lons):
    """The distance from a point to another one, or to many, that are not too far away."""
    return np.hypot((lats - lat) * KM, (lons - lon) * KM * math.cos(math.radians(lat)))


def km_outside(shape, lat, lon):
    """How far a point lies outside a shape, or 0."""
    scale = np.array([KM * math.cos(math.radians(lat)), KM])
    return shapely.distance(shapely.transform(shape, lambda xy: xy * scale), shapely.Point(*(lon, lat) * scale))


def box(pin, bounds):
    """West, south, east and north in whole hundredths of a degree from the pin, rounded outward."""
    (lat, lon), (west, south, east, north) = pin, bounds
    low, high = ([round((edge - at) * 100, 4) for edge, at in edges]
                 for edges in (((west, lon), (south, lat)), ((east, lon), (north, lat))))
    return [*(min(math.floor(step), 0) for step in low), *(max(math.ceil(step), 0) for step in high)]


def plain(name):
    """A name for comparing: no accents, capitals, spaces or signs, and Saint, Mount and Fort written out."""
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    for short, long in ("st", "saint"), ("mt", "mount"), ("ft", "fort"):
        name = re.sub(rf"\b{short}\b", long, name)
    return re.sub("[^a-z0-9]", "", name)


def read_shapes(path, bbox=None):
    """The attributes and the shapes in a Census shapefile, or only those that touch a box."""
    with shapefile.Reader(str(path), encoding="utf-8") as reader:
        found = list(reader.iterShapeRecords(bbox=bbox))
    return [f.record.as_dict() for f in found], [to_shape(f.shape.__geo_interface__) for f in found]


def read_blocks(path):
    """The names of the counties by number, and the tract, people, latitude and longitude of every census block."""
    counties, blocks, everybody = {}, [], None
    with zipfile.ZipFile(path) as z, z.open("txgeo2020.pl") as lines:
        for line in lines:                    # one line for each area of any kind: PLST|TX|its level|...
            level = line[8:11]
            if level not in (b"040", b"050", b"750"):
                continue
            field = line.split(b"|")
            code, name, people = field[9], field[86], int(field[90])
            if level == b"750":
                blocks.append((int(code[:11]), people, float(field[92]), float(field[93])))
            elif level == b"050":
                counties[int(code[2:])] = name.decode("latin-1")
            else:
                everybody = people
    tracts, people, lat, lon = map(np.array, zip(*blocks))
    if people.sum() != everybody:
        raise SystemExit(f"{path.name}: the blocks have {people.sum()} people, the state {everybody}")
    return counties, tracts, people, lat, lon


def read_estimates(path):
    """The newest estimate of the number of people in each incorporated place, by its code."""
    with open(path, encoding="latin-1", newline="") as f:
        rows = list(csv.DictReader(f))
    newest = max(column for column in rows[0] if column.startswith("POPESTIMATE"))
    return {"48" + row["PLACE"]: int(row[newest]) for row in rows if row["SUMLEV"] == "162"}


def read_settlements(path):
    """The populated places in GNIS as (name, county, latitude, longitude), by their plain name."""
    settlements = defaultdict(list)
    with zipfile.ZipFile(path) as z, z.open("Text/DomesticNames_TX.txt") as f:
        for row in csv.DictReader(io.TextIOWrapper(f, "utf-8-sig"), delimiter="|", quoting=csv.QUOTE_NONE):
            if row["feature_class"] == "Populated Place":
                settlements[plain(row["feature_name"])].append((
                    row["feature_name"], int(row["county_numeric"]),
                    float(row["prim_lat_dec"]), float(row["prim_long_dec"])))
    return settlements


def read_post_offices(path):
    """The city and the state of each ZIP code's post office."""
    with zipfile.ZipFile(path) as z, z.open("zbp23totals.txt") as f:
        return {row["zip"]: (row["city"], row["stabbr"]) for row in csv.DictReader(io.TextIOWrapper(f, "latin-1"))}


if __name__ == "__main__":
    main()
