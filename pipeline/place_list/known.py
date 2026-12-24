"""Builds the list of well-known places for the search box: airports, colleges and hospitals.

    python -m pipeline.place_list.known --sources FOLDER

Run it from the repo root; README.md says where the seven source files come from. It
writes frontend/src/data/known_places.json. The files say which places are big enough
and where they are, the tables below what people call them. Nothing is written when a
table no longer fits its file. The same files give the same bytes every time.
"""
import argparse
import csv
import gzip
import io
import json
import re
import warnings
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

import openpyxl

from pipeline.place_list.build import OUT as PLACES, ROOT, km_between, plain

OUT = PLACES.with_name("known_places.json")
SOURCE = ("OurAirports, Federal Aviation Administration, National Center for Education Statistics, "
          "Centers for Medicare & Medicaid Services and U.S. Geological Survey, public domain; "
          "pipeline/place_list/README.md lists the files")

AIRPORT_POINTS = "airports.csv"
BOARDINGS = "arp-cy2025-commercial-service-enplanements.xlsx"
COLLEGE_POINTS = "HD2024.zip"
ENROLLMENT = "DRVEF122024.zip"
HOSPITAL_BEDS = "Hospital_and_other.DATA.Q3_2026.csv"
USGS_COLLEGES = "usgs_colleges.json"
USGS_HOSPITALS = "usgs_hospitals.json"

STUDENTS = 2400     # in a year, for "at least about 2,500"
BEDS = 225          # for "at least about 250"
TERMINAL = 3        # km that a terminal may be from the airport's point
AROUND = 40         # km that a place may be from its city's point

# The code, the name, the city, the terminal and other names besides the code. The
# terminals were read off USGS aerial images: the airports' own points are mostly
# between the runways.
AIRPORTS = {
    "DFW": ("Dallas Fort Worth International Airport", "Dallas", 32.8968, -97.0380),
    "IAH": ("George Bush Intercontinental Airport", "Houston", 29.9864, -95.3415, "Bush Intercontinental Airport", "Houston Intercontinental Airport"),
    "AUS": ("Austin-Bergstrom International Airport", "Austin", 30.2025, -97.6668, "ABIA", "Bergstrom"),
    "DAL": ("Dallas Love Field", "Dallas", 32.8448, -96.8496, "Love Field"),
    "HOU": ("William P. Hobby Airport", "Houston", 29.6541, -95.2770, "Hobby"),
    "SAT": ("San Antonio International Airport", "San Antonio", 29.5273, -98.4720),
    "ELP": ("El Paso International Airport", "El Paso", 31.7993, -106.3958),
    "MAF": ("Midland International Air and Space Port", "Midland", 31.9373, -102.2076, "Midland International Airport"),
    "HRL": ("Valley International Airport", "Harlingen", 26.2238, -97.6620),
    "LBB": ("Lubbock Preston Smith International Airport", "Lubbock", 33.6570, -101.8213),
    "MFE": ("McAllen International Airport", "McAllen", 26.1805, -98.2397, "Miller International Airport"),
    "AMA": ("Rick Husband Amarillo International Airport", "Amarillo", 35.2186, -101.7055),
    "CRP": ("Corpus Christi International Airport", "Corpus Christi", 27.7744, -97.5024),
    "LRD": ("Laredo International Airport", "Laredo", 27.5435, -99.4557),
    "BRO": ("Brownsville South Padre Island International Airport", "Brownsville", 25.9063, -97.4325),
    "GRK": ("Killeen Regional Airport", "Killeen", 31.0619, -97.8212, "Killeen-Fort Hood Regional Airport", "Robert Gray Army Airfield"),
    "ABI": ("Abilene Regional Airport", "Abilene", 32.4117, -99.6802),
    "CLL": ("Easterwood Airport", "College Station", 30.5934, -96.3665, "Easterwood Field"),
    "ACT": ("Waco Regional Airport", "Waco", 31.6093, -97.2234),
    "TYR": ("Tyler Pounds Regional Airport", "Tyler", 32.3511, -95.4094),
    "SJT": ("San Angelo Regional Airport", "San Angelo", 31.3577, -100.5031, "Mathis Field"),
    "GGG": ("East Texas Regional Airport", "Longview", 32.3875, -94.7193),
    "BPT": ("Jack Brooks Regional Airport", "Beaumont", 29.9548, -94.0185, "Southeast Texas Regional Airport"),
    "SPS": ("Wichita Falls Regional Airport", "Wichita Falls", 33.9648, -98.4918, "Wichita Falls Municipal Airport"),
    "VCT": ("Victoria Regional Airport", "Victoria", 28.8454, -96.9200),
    "DTX": ("McKinney National Airport", "McKinney", 33.1705, -96.5853, "TKI", "Collin County Regional Airport"),
}
# McKinney has airline flights since November 2026. The files do not know that yet, and
# the images do not show the terminal; its point is from the FAA airport diagram.
NEW = {"DTX"}

# The IPEDS number, the name and other names. A college that is not here has its
# name from the file.
COLLEGES = {
    "222178": ("Abilene Christian University", "ACU"),
    "222831": ("Angelo State University", "ASU"),
    "222992": ("Austin Community College", "ACC"),
    "223427": ("Blinn College",),
    "223816": ("Central Texas College", "CTC"),
    "224110": ("North Central Texas College", "NCTC"),
    "224147": ("Texas A&M University-Corpus Christi", "TAMUCC"),
    "224226": ("Dallas Baptist University", "DBU"),
    "224305": ("Dallas Theological Seminary", "DTS"),
    "224545": ("Texas A&M University-Texarkana", "TAMUT"),
    "224554": ("East Texas A&M University", "Texas A&M University-Commerce"),
    "225070": ("Grayson College", "Grayson County College"),
    "225308": ("Trinity Valley Community College", "TVCC"),
    "225399": ("Houston Christian University", "HCU", "Houston Baptist University"),
    "225414": ("University of Houston-Clear Lake", "UHCL", "UH Clear Lake"),
    "225432": ("University of Houston-Downtown", "UHD", "UH Downtown"),
    "225502": ("Texas A&M University-Victoria", "University of Houston-Victoria", "UHV"),
    "225511": ("University of Houston", "UH", "U of H"),
    "225627": ("University of the Incarnate Word", "UIW"),
    "226116": ("Lamar State College-Port Arthur", "LSCPA"),
    "226134": ("Laredo College", "Laredo Community College"),
    "226152": ("Texas A&M International University", "TAMIU"),
    "226408": ("College of the Mainland", "COM"),
    "226471": ("University of Mary Hardin-Baylor", "UMHB"),
    "226578": ("McLennan Community College", "MCC"),
    "226833": ("Midwestern State University", "MSU Texas"),
    "227216": ("University of North Texas", "UNT"),
    "227225": ("Northeast Texas Community College", "NTCC"),
    "227331": ("Our Lady of the Lake University", "OLLU"),
    "227368": ("University of Texas Rio Grande Valley", "UTRGV", "UT Pan American"),
    "227377": ("Texas Southmost College", "TSC"),
    "227401": ("Paris Junior College", "PJC"),
    "227526": ("Prairie View A&M University", "PVAMU"),
    "227854": ("St. Philip's College",),
    "227845": ("St. Edward's University",),
    "227863": ("University of St. Thomas", "UST"),
    "227881": ("Sam Houston State University", "SHSU"),
    "227924": ("San Antonio College", "SAC"),
    "227979": ("San Jacinto College", "San Jac"),
    "228158": ("South Plains College", "SPC"),
    "228246": ("Southern Methodist University", "SMU"),
    "228316": ("Southwest Texas College", "Southwest Texas Junior College", "SWTJC"),
    "228431": ("Stephen F. Austin State University", "SFA"),
    "228459": ("Texas State University", "TXST", "Southwest Texas State University"),
    "228547": ("Tarrant County College", "TCC"),
    "228635": ("UT Southwestern Medical Center", "UTSW", "University of Texas Southwestern Medical Center"),
    "228644": ("UT Health San Antonio", "University of Texas Health Science Center at San Antonio"),
    "228653": ("University of Texas Medical Branch", "UTMB"),
    "228705": ("Texas A&M University-Kingsville", "TAMUK"),
    "228723": ("Texas A&M University", "Texas A&M", "TAMU"),
    "228769": ("University of Texas at Arlington", "UTA", "UT Arlington"),
    "228778": ("University of Texas at Austin", "UT Austin", "UT", "University of Texas"),
    "228787": ("University of Texas at Dallas", "UTD", "UT Dallas"),
    "228796": ("University of Texas at El Paso", "UTEP"),
    "228802": ("University of Texas at Tyler", "UT Tyler"),
    "228875": ("Texas Christian University", "TCU"),
    "228909": ("UNT Health Fort Worth", "UNTHSC", "University of North Texas Health Science Center"),
    "229018": ("University of Texas Permian Basin", "UTPB"),
    "229027": ("University of Texas at San Antonio", "UTSA", "UT San Antonio"),
    "229063": ("Texas Southern University", "TSU"),
    "229115": ("Texas Tech University", "TTU"),
    "229179": ("Texas Woman's University", "TWU"),
    "229300": ("UTHealth Houston", "UT Health Science Center at Houston", "University of Texas Health Science Center at Houston"),
    "229337": ("Texas Tech University Health Sciences Center", "TTUHSC"),
    "229355": ("Tyler Junior College", "TJC"),
    "229814": ("West Texas A&M University", "WTAMU", "WT"),
    "229841": ("Wharton County Junior College", "WCJC"),
    "409315": ("South Texas College", "STC"),
    "420398": ("Northwest Vista College", "NVC"),
    "441760": ("Lamar Institute of Technology", "LIT"),
    "459949": ("Texas A&M University-San Antonio", "TAMUSA"),
    "483036": ("Texas A&M University-Central Texas", "TAMUCT"),
    "484905": ("University of North Texas at Dallas", "UNT Dallas"),
    "487320": ("Texas State Technical College", "TSTC"),
    "494603": ("Southwestern Baptist Theological Seminary", "SWBTS"),
}

# Colleges whose point in the file is only an office. They are listed by campus, each
# with its city and other names; Houston City College only by its central campus.
CAMPUSES = {
    "227182": [
        ("Lone Star College-CyFair", "Cypress", "Cy-Fair College"),
        ("Lone Star College-North Harris", "Houston", "North Harris College"),
        ("Lone Star College-Montgomery", "Conroe", "Montgomery College"),
        ("Lone Star College-Kingwood", "Kingwood", "Kingwood College"),
        ("Lone Star College-University Park", "Houston"),
        ("Lone Star College-Tomball", "Tomball", "Tomball College"),
    ],
    "224615": [
        ("Dallas College Richland Campus", "Dallas", "Richland College"),
        ("Dallas College Eastfield Campus", "Mesquite", "Eastfield College"),
        ("Dallas College Brookhaven Campus", "Farmers Branch", "Brookhaven College"),
        ("Dallas College North Lake Campus", "Irving", "North Lake College"),
        ("Dallas College Mountain View Campus", "Dallas", "Mountain View College"),
        ("Dallas College El Centro Campus", "Dallas", "El Centro College", "Dallas College"),  # downtown
        ("Dallas College Cedar Valley Campus", "Lancaster", "Cedar Valley College"),
    ],
    "225423": [("Houston City College", "Houston", "HCC", "Houston Community College")],
    "247834": [
        ("Collin College Plano Campus", "Plano", "Collin College Spring Creek Campus"),
        ("Collin College Frisco Campus", "Frisco", "Collin College Preston Ridge Campus"),
        ("Collin College McKinney Campus", "McKinney", "Collin College Central Park Campus"),
        ("Collin College Wylie Campus", "Wylie"),
    ],
    "224642": [
        ("El Paso Community College Valle Verde Campus", "El Paso", "EPCC Valle Verde"),
        ("El Paso Community College Transmountain Campus", "El Paso", "EPCC Transmountain"),
        ("El Paso Community College Northwest Campus", "El Paso", "EPCC Northwest"),
        ("El Paso Community College Mission del Paso Campus", "El Paso", "EPCC Mission del Paso"),
    ],
}

# The Medicare number, the name, the city and other names. Some hospitals share a number.
HOSPITALS = [
    ("450058", "Baptist Medical Center", "San Antonio"),
    ("450058", "North Central Baptist Hospital", "San Antonio"),
    ("450058", "Northeast Baptist Hospital", "San Antonio"),
    ("450058", "St. Luke's Baptist Hospital", "San Antonio"),
    ("450184", "Memorial Hermann Southwest Hospital", "Houston"),
    ("450184", "Memorial Hermann The Woodlands Medical Center", "The Woodlands"),
    ("450184", "Memorial Hermann Southeast Hospital", "Houston"),
    ("450184", "Memorial Hermann Greater Heights Hospital", "Houston", "Memorial Hermann Northwest Hospital"),
    ("450358", "Houston Methodist Hospital", "Houston", "Methodist Hospital"),
    ("450018", "UTMB John Sealy Hospital", "Galveston", "UTMB", "Jennie Sealy Hospital"),
    ("450068", "Memorial Hermann-Texas Medical Center", "Houston", "Memorial Hermann", "Hermann Hospital", "Children's Memorial Hermann Hospital"),
    ("450388", "Methodist Hospital", "San Antonio"),
    ("450388", "Methodist Children's Hospital", "San Antonio"),
    ("450388", "Methodist Hospital Metropolitan", "San Antonio"),
    ("450388", "Methodist Hospital Specialty and Transplant", "San Antonio"),
    ("450046", "CHRISTUS Spohn Hospital Corpus Christi - Shoreline", "Corpus Christi"),
    ("450213", "University Hospital", "San Antonio", "University Health"),
    ("450289", "Ben Taub Hospital", "Houston", "Ben Taub General Hospital"),
    ("450289", "Lyndon B. Johnson Hospital", "Houston", "LBJ Hospital"),
    ("450015", "Parkland Memorial Hospital", "Dallas"),
    ("450647", "Medical City Dallas", "Dallas", "Medical City Children's Hospital"),
    ("453304", "Texas Children's Hospital", "Houston", "TCH"),
    ("450135", "Texas Health Harris Methodist Hospital Fort Worth", "Fort Worth"),
    ("450021", "Baylor University Medical Center", "Dallas", "BUMC"),
    ("450193", "Baylor St. Luke's Medical Center", "Houston", "CommonSpirit Baylor St. Luke's Medical Center", "St. Luke's Episcopal Hospital", "Texas Heart Institute"),
    ("450119", "South Texas Health System McAllen", "McAllen", "McAllen Medical Center"),
    ("450119", "South Texas Health System Edinburg", "Edinburg", "Edinburg Regional Medical Center"),
    ("450462", "Texas Health Presbyterian Hospital Dallas", "Dallas", "Presby Dallas"),
    ("450044", "William P. Clements Jr. University Hospital", "Dallas", "UT Southwestern University Hospital"),
    ("450610", "Memorial Hermann Memorial City Medical Center", "Houston"),
    ("450035", "St. Joseph Medical Center", "Houston"),
    ("450801", "CHRISTUS St. Michael Hospital - Texarkana", "Texarkana"),
    ("450076", "MD Anderson Cancer Center", "Houston", "UT MD Anderson"),
    ("450054", "Baylor Scott & White Medical Center - Temple", "Temple", "Scott & White Memorial Hospital"),
    ("453315", "CHRISTUS Children's Hospital", "San Antonio", "Children's Hospital of San Antonio", "Santa Rosa Children's Hospital"),
    ("450107", "Las Palmas Medical Center", "El Paso"),
    ("450107", "Del Sol Medical Center", "El Paso"),
    ("450788", "Corpus Christi Medical Center Doctors Regional", "Corpus Christi", "Doctors Regional Medical Center"),
    ("450779", "Texas Health Harris Methodist Hospital Southwest Fort Worth", "Fort Worth"),
    ("450431", "St. David's Medical Center", "Austin"),
    ("450775", "HCA Houston Healthcare Kingwood", "Kingwood", "Kingwood Medical Center"),
    ("450571", "Shannon Medical Center", "San Angelo"),
    ("450229", "Hendrick Medical Center", "Abilene"),
    ("450039", "John Peter Smith Hospital", "Fort Worth", "JPS"),
    ("450102", "CHRISTUS Mother Frances Hospital - Tyler", "Tyler", "Trinity Mother Frances Hospital"),
    ("450651", "Medical City Plano", "Plano"),
    ("450237", "CHRISTUS Santa Rosa Hospital - Westover Hills", "San Antonio"),
    ("450033", "Valley Baptist Medical Center - Harlingen", "Harlingen"),
    ("450032", "CHRISTUS Good Shepherd Medical Center - Longview", "Longview"),
    ("450010", "United Regional Health Care System", "Wichita Falls"),
    ("450133", "Midland Memorial Hospital", "Midland"),
    ("450137", "Baylor Scott & White All Saints Medical Center", "Fort Worth"),
    ("450617", "HCA Houston Healthcare Clear Lake", "Webster", "Clear Lake Regional Medical Center"),
    ("450056", "Ascension Seton Medical Center Austin", "Austin", "Seton Main"),
    ("450537", "Methodist Richardson Medical Center", "Richardson", "Richardson Regional Medical Center"),
    ("450869", "Doctors Hospital at Renaissance", "Edinburg", "DHR Health"),
    ("450809", "St. David's North Austin Medical Center", "Austin"),
    ("450659", "HCA Houston Healthcare Medical Center", "Houston", "Park Plaza Hospital"),
    ("450686", "University Medical Center", "Lubbock", "UMC"),
    ("450209", "Northwest Texas Hospital", "Amarillo"),
    ("453302", "Children's Medical Center Dallas", "Dallas"),
    ("450034", "CHRISTUS Southeast Texas Hospital - St. Elizabeth", "Beaumont"),
    ("450002", "The Hospitals of Providence Memorial Campus", "El Paso", "Providence Memorial Hospital"),
    ("450346", "Baptist Hospitals of Southeast Texas", "Beaumont"),
    ("450097", "HCA Houston Healthcare Southeast", "Pasadena", "Bayshore Medical Center"),
    ("450051", "Methodist Dallas Medical Center", "Dallas"),
    ("450040", "Covenant Medical Center", "Lubbock"),
    ("453300", "Cook Children's Medical Center", "Fort Worth"),
    ("450231", "BSA Hospital", "Amarillo", "Baptist St. Anthony's Hospital"),
    ("450083", "UT Health Tyler", "Tyler", "East Texas Medical Center", "ETMC"),
    ("450638", "HCA Houston Healthcare Northwest", "Houston"),
    ("450675", "Medical City Arlington", "Arlington"),
    ("450324", "Texoma Medical Center", "Denison"),
    ("450674", "The Woman's Hospital of Texas", "Houston", "Women's Hospital of Texas"),
    ("450132", "Medical Center Hospital", "Odessa", "MCH"),
    ("450677", "Texas Health Huguley Hospital Fort Worth South", "Burleson"),
    ("450064", "Texas Health Arlington Memorial Hospital", "Arlington"),
    ("450196", "Paris Regional Health", "Paris"),
    ("450713", "St. David's South Austin Medical Center", "Austin"),
    ("450844", "Houston Methodist Willowbrook Hospital", "Houston"),
    ("450024", "University Medical Center of El Paso", "El Paso", "UMC", "Thomason Hospital"),
    ("450820", "Houston Methodist Sugar Land Hospital", "Sugar Land"),
    ("450771", "Texas Health Presbyterian Hospital Plano", "Plano"),
    ("450222", "HCA Houston Healthcare Conroe", "Conroe", "Conroe Regional Medical Center"),
    ("450029", "Laredo Medical Center", "Laredo"),
    ("450672", "Medical City Fort Worth", "Fort Worth", "Plaza Medical Center"),
    ("450711", "Rio Grande Regional Hospital", "McAllen"),
    ("450011", "St. Joseph Hospital - Bryan", "Bryan", "CommonSpirit St. Joseph Hospital - Bryan", "St. Joseph Health Regional Hospital"),
    ("450272", "CHRISTUS Santa Rosa Hospital - San Marcos", "San Marcos", "Central Texas Medical Center"),
    ("450644", "HCA Houston Healthcare West", "Houston"),
    ("670077", "Houston Methodist West Hospital", "Houston"),
    ("453310", "Dell Children's Medical Center", "Austin"),
    ("450176", "Mission Regional Medical Center", "Mission"),
    ("450847", "Memorial Hermann Katy Hospital", "Katy"),
    ("670023", "Methodist Mansfield Medical Center", "Mansfield"),
    ("670122", "Houston Methodist The Woodlands Hospital", "The Woodlands"),
    ("670055", "Methodist Hospital Stone Oak", "San Antonio"),
    ("450670", "HCA Houston Healthcare Tomball", "Tomball", "Tomball Regional Medical Center"),
    ("450079", "Baylor Scott & White Medical Center - Irving", "Irving"),
    ("450639", "Texas Health Harris Methodist Hospital Hurst-Euless-Bedford", "Bedford", "Texas Health HEB"),
    ("450723", "Methodist Southwest Medical Center", "Dallas", "Methodist Charlton Medical Center"),
    ("450690", "UT Health North Campus Tyler", "Tyler", "UT Health Science Center at Tyler"),
    ("450668", "The Hospitals of Providence Sierra Campus", "El Paso", "Sierra Medical Center"),
    ("450211", "St. Luke's Hospital - Lufkin", "Lufkin", "CommonSpirit St. Luke's Hospital - Lufkin", "CHI St. Luke's Health Memorial"),
    ("450147", "DeTar Hospital Navarro", "Victoria"),
    ("670034", "Baylor Scott & White Medical Center - Round Rock", "Round Rock"),
    ("670041", "Ascension Seton Williamson", "Round Rock"),
    ("450563", "Baylor Scott & White Medical Center - Grapevine", "Grapevine"),
    ("450023", "Citizens Medical Center", "Victoria"),
    ("450101", "Baylor Scott & White Medical Center - Hillcrest", "Waco", "Hillcrest Baptist Medical Center"),
    ("450684", "Memorial Hermann Northeast Hospital", "Humble"),
    ("450743", "Texas Health Presbyterian Hospital Denton", "Denton"),
    ("450469", "Wilson N. Jones Regional Medical Center", "Sherman"),
    ("450862", "St. Luke's Hospital - The Woodlands", "The Woodlands", "CommonSpirit St. Luke's Hospital - The Woodlands"),
    ("450028", "Valley Baptist Medical Center - Brownsville", "Brownsville"),
    ("450124", "Dell Seton Medical Center at The University of Texas", "Austin", "Brackenridge Hospital", "University Medical Center Brackenridge"),
    ("670047", "The Hospitals of Providence East Campus", "El Paso", "Sierra Providence East Medical Center"),
    ("450042", "Ascension Providence", "Waco", "Providence Health Center"),
    ("450128", "Knapp Medical Center", "Weslaco"),
    ("450152", "AdventHealth Central Texas", "Killeen", "Metroplex Hospital"),
    ("450678", "White Rock Medical Center", "Dallas", "Doctors Hospital at White Rock Lake"),
    ("450508", "Nacogdoches Memorial Hospital", "Nacogdoches"),
    ("450424", "Houston Methodist Baytown Hospital", "Baytown", "San Jacinto Methodist Hospital"),
    ("450661", "Odessa Regional Medical Center", "Odessa"),
    ("450702", "Longview Regional Medical Center", "Longview"),
    ("450403", "Medical City McKinney", "McKinney", "Medical Center of McKinney"),
    ("453306", "Covenant Children's Hospital", "Lubbock"),
    ("453301", "Driscoll Children's Hospital", "Corpus Christi"),
    ("", "Michael E. DeBakey VA Medical Center", "Houston", "Houston VA Hospital"),
    ("", "Dallas VA Medical Center", "Dallas", "Dallas VA Hospital"),
    ("", "Audie L. Murphy VA Hospital", "San Antonio", "San Antonio VA Hospital"),
    ("", "Brooke Army Medical Center", "San Antonio", "BAMC", "San Antonio Military Medical Center"),
    ("", "Olin E. Teague VA Medical Center", "Temple", "Temple VA Hospital"),
]
# Chosen by hand: two children's hospitals below BEDS, the best known of their region,
# and the federal hospitals, whose beds the file does not count.
BY_HAND = {"453306", "453301", ""}

# The names above that the USGS files have in another form.
IN_USGS = {
    "Houston City College": "Houston Community College - Central Campus",
    "Dallas College Brookhaven Campus": "Brookhaven College",
    "Dallas College North Lake Campus": "North Lake College",
    "Dallas College Cedar Valley Campus": "Cedar Valley College",
    "UTMB John Sealy Hospital": "UTMB Health - John Sealy Hospital",
    "Memorial Hermann-Texas Medical Center": "Children's Memorial Hermann Hospital",
    "Lyndon B. Johnson Hospital": "Lyndon Baines Johnson General Hospital",
    "Medical City Dallas": "Medical City Dallas Hospital",
    "Texas Health Harris Methodist Hospital Fort Worth": "Texas Health Harris Methodist Hospital",
    "South Texas Health System Edinburg": "Edinburg Regional Medical Center",
    "William P. Clements Jr. University Hospital": "UT Southwestern Medical Center",
    "CHRISTUS St. Michael Hospital - Texarkana": "CHRISTUS Saint Michael Hospital",
    "MD Anderson Cancer Center": "University of Texas MD Anderson Cancer Center",
    "Texas Health Harris Methodist Hospital Southwest Fort Worth": "Texas Health Harris Methodist Southwest Hospital",
    "United Regional Health Care System": "United Regional Hospital and Emergency Room",
    "University Medical Center": "UMC Health System",
    "Children's Medical Center Dallas": "Childrens Medical Center of Dallas",
    "CHRISTUS Southeast Texas Hospital - St. Elizabeth": "CHRISTUS Southeast Saint Elizabeth Hospital",
    "The Hospitals of Providence Memorial Campus": "The Hospitals of Providence Children's Hospital",
    "HCA Houston Healthcare Southeast": "Bayshore Medical Center",
    "BSA Hospital": "Baptist Saint Anthonys Hospital",
    "HCA Houston Healthcare Northwest": "Houston Healthcare Northwest Medical Center",
    "Paris Regional Health": "Paris Regional Medical Center North Campus",
    "HCA Houston Healthcare Conroe": "Conroe Regional Medical Center",
    "St. Joseph Hospital - Bryan": "Saint Joseph Health Regional Hospital",
    "Dell Children's Medical Center": "Dell Children's Medical Center of Central Texas",
    "Texas Health Harris Methodist Hospital Hurst-Euless-Bedford": "Texas Health Harris Methodist Hospital",
    "Methodist Southwest Medical Center": "Methodist Charlton Family Medicine Center",
    "UT Health North Campus Tyler": "University of Texas Health Science Center at Tyler",
    "St. Luke's Hospital - Lufkin": "CHI Saint Luke's Health - Memorial Lufkin Hospital",
    "St. Luke's Hospital - The Woodlands": "Saint Luke's The Woodlands Hospital",
    "Medical City McKinney": "Medical Center of McKinney",
    "Michael E. DeBakey VA Medical Center": "Michael Debakey Veteran Affairs Medical Center",
    "Dallas VA Medical Center": "Dallas Veterans Affairs Medical Center",
    "Audie L. Murphy VA Hospital": "Audie L Murphy Veterans Affairs Hospital",
    "Olin E. Teague VA Medical Center": "Olin E Teague Veterans Affairs Medical Center",
}


def main():
    parser = argparse.ArgumentParser(prog="python -m pipeline.place_list.known",
                                     description="Builds the list of well-known places the search box knows.")
    parser.add_argument("--sources", type=Path, required=True,
                        help="the folder with the seven source files that README.md lists")
    parser.add_argument("--out", type=Path, default=OUT,
                        help=f"the list (default: {OUT.relative_to(ROOT)})")
    args = parser.parse_args()

    cities = read_cities()
    groups = {"airports": list_airports(args.sources),
              "colleges": list_colleges(args.sources, cities),
              "hospitals": list_hospitals(args.sources, cities)}
    for place in sum(groups.values(), []):
        if km_between(*cities[place["city"]], *place["at"]) > AROUND:
            raise SystemExit(f"{place['name']} is not in {place['city']}")
    data = json.dumps({"source": SOURCE, **{
        group: [[p["name"], p["city"], *(round(degrees, 4) for degrees in p["at"]), p["others"]]
                for p in sorted(places, key=lambda p: -p["size"])] for group, places in groups.items()
    }}, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    args.out.write_bytes(data)

    print(", ".join(f"{len(places)} {group}" for group, places in groups.items()))
    print(f"wrote {args.out} ({len(data):,} bytes, {len(gzip.compress(data, 9)):,} gzipped)")


def list_airports(sources):
    """Every airport with airline flights, by boardings."""
    with open(sources / AIRPORT_POINTS, encoding="utf-8", newline="") as f:
        points = {row["iata_code"]: row for row in csv.DictReader(f) if row["iso_region"] == "US-TX"}
    boardings, airports = read_boardings(sources / BOARDINGS), []
    served = {code for code in boardings if code in points and points[code]["scheduled_service"] == "yes"}
    compare("AIRPORTS", AIRPORTS.keys() - NEW, served, BOARDINGS)
    for code, (name, city, lat, lon, *others) in AIRPORTS.items():
        if km_between(lat, lon, float(points[code]["latitude_deg"]), float(points[code]["longitude_deg"])) > TERMINAL:
            raise SystemExit(f"{name}: the terminal is not at the airport")
        airports.append({"name": name, "city": city, "at": (lat, lon), "others": [code, *others], "size": boardings.get(code, 0)})
    return airports


def list_colleges(sources, cities):
    """Every public or nonprofit college with enough students, by the number of students."""
    students = {row["UNITID"]: int(row["UNDUP"] or 0) for row in read_ipeds(sources / ENROLLMENT)}
    rows = {row["UNITID"]: row for row in read_ipeds(sources / COLLEGE_POINTS)
            if row["STABBR"] == "TX" and row["CONTROL"] in ("1", "2") and students.get(row["UNITID"], 0) >= STUDENTS}
    compare("COLLEGES and CAMPUSES", COLLEGES.keys() | CAMPUSES.keys(), rows.keys(), COLLEGE_POINTS, only_gone=True)
    structures, colleges = read_structures(sources / USGS_COLLEGES), []
    for code, row in rows.items():
        for name, city, *others in CAMPUSES.get(code, []):
            colleges.append({"name": name, "city": city, "at": find(structures, name, cities[city]), "others": others,
                             "size": students[code] / len(CAMPUSES[code])})
        if code not in CAMPUSES:
            name, *others = COLLEGES.get(code, [row["INSTNM"].removeprefix("The ").replace("A & M", "A&M")])
            colleges.append({"name": name, "city": row["CITY"], "at": (float(row["LATITUDE"]), float(row["LONGITUD"])),
                             "others": others, "size": students[code]})
    return colleges


def list_hospitals(sources, cities):
    """Every general and children's hospital with enough beds, and those chosen by hand, by the number of beds."""
    with open(sources / HOSPITAL_BEDS, encoding="latin-1", newline="") as f:
        beds = {row["PRVDR_NUM"]: float(row["BED_CNT"] or 0) for row in csv.DictReader(f)
                if row["STATE_CD"] == "TX" and row["PGM_TRMNTN_CD"] == "00"                       # not closed
                and row["PRVDR_CTGRY_CD"] == "01" and row["PRVDR_CTGRY_SBTYP_CD"] in ("01", "06")}  # general, children's
    sharing = Counter(number for number, *_ in HOSPITALS)
    compare("HOSPITALS", sharing.keys() - BY_HAND, {number for number, n in beds.items() if n >= BEDS}, HOSPITAL_BEDS)
    structures = read_structures(sources / USGS_HOSPITALS)
    return [{"name": name, "city": city, "at": find(structures, name, cities[city]), "others": others,
             "size": beds.get(number, 0) / sharing[number]} for number, name, city, *others in HOSPITALS]


def compare(table, listed, found, file, only_gone=False):
    """Stops when a table names something that is not in its file (any more), or lacks something that is."""
    if gone := listed - found:
        raise SystemExit(f"{file} has no {', '.join(sorted(gone))} of that size; {table} in known.py has them")
    if not only_gone and (new := found - listed):
        raise SystemExit(f"{file} also has {', '.join(sorted(new))}; add them to {table} in known.py")


def find(structures, name, city):
    """The point of a building in a USGS file. If several have the name, it is the one nearest to its city."""
    found = structures[bare(IN_USGS.get(name, name))]
    if not found:
        raise SystemExit(f"the USGS file has no {IN_USGS.get(name, name)}; correct IN_USGS in known.py")
    return min(found, key=lambda at: km_between(*city, *at))


def bare(name):
    """A name for finding it in a USGS file, without the words that are often left out."""
    return plain(re.sub(r"\b(the|and|hospital|campus)\b", "", name.lower()))


def read_cities():
    """The point of each city in places.json, by name. Of two with the same name it is the bigger one."""
    cities = {}
    for name, _, _, lat, lon, *_ in json.loads(PLACES.read_text(encoding="utf-8"))["cities"]:
        cities.setdefault(name, (lat, lon))
    return cities


def read_boardings(path):
    """The passengers who boarded at each airport in the newest year, by the airport's code."""
    warnings.filterwarnings("ignore", "Cannot parse header or footer")
    rows = openpyxl.load_workbook(path, read_only=True).worksheets[0].iter_rows(values_only=True)
    header = next(row for row in rows if "Locid" in row)
    newest = next(i for i, column in enumerate(header) if str(column).endswith("Enplanements"))
    return {row[header.index("Locid")]: row[newest] for row in rows if row[header.index("ST")] == "TX"}


def read_ipeds(path):
    """The rows of the table in an IPEDS file."""
    with zipfile.ZipFile(path) as z, z.open(f"{path.stem}.csv") as f:
        return list(csv.DictReader(io.TextIOWrapper(f, "utf-8-sig")))


def read_structures(path):
    """The points in a USGS file, by their bare name."""
    points = defaultdict(list)
    for feature in json.loads(path.read_text(encoding="utf-8"))["features"]:
        lon, lat = feature["geometry"]["coordinates"]
        points[bare(feature["properties"]["name"])].append((lat, lon))
    return points


if __name__ == "__main__":
    main()
