"""Census tract median household income for the fairness check (spec 1.8).

Each sensor is placed in its 2020 Census tract (TIGERweb tracts, point in
polygon) and given that tract's median household income from the American
Community Survey 5-year estimates, table B19013 (2020-2024 release, the latest
published). The Census Data API now requires a key, so the income comes from
the Census Bureau's table-based summary file for B19013, which is a plain
download (cached in alerts/data/raw/acs/). Tracts with no estimate (for
example no households) get None.
"""
from __future__ import annotations

import io
import time

import requests

from . import config as C
from . import geo

ACS_YEAR = 2024
ACS_URL = (f"https://www2.census.gov/programs-surveys/acs/summary_file/{ACS_YEAR}/table-based-SF/data/"
           f"5YRData/acsdt5y{ACS_YEAR}-b19013.dat")
ACS_LABEL = "ACS 2020-2024 5-year estimates, table B19013 (median household income, 2024 dollars)"


def _download() -> str:
    path = C.RAW / "acs" / f"acsdt5y{ACS_YEAR}-b19013.dat"
    if path.exists():
        return path.read_text(encoding="utf-8", errors="replace")
    for attempt in range(5):
        try:
            r = requests.get(ACS_URL, headers={"User-Agent": "shared-skies-alerts/1.0"}, timeout=180)
            if r.status_code == 200:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(r.content)
                return r.content.decode("utf-8", errors="replace")
        except requests.RequestException:
            pass
        time.sleep(2 ** attempt)
    raise RuntimeError("could not download the ACS B19013 summary file")


def tract_incomes() -> dict[str, float | None]:
    """{11-digit tract GEOID: median household income or None} for the
    training counties' tracts."""
    text = _download()
    lines = text.splitlines()
    header = lines[0].split("|")
    gi, ei = header.index("GEO_ID"), header.index("B19013_E001")
    want = tuple(f"1400000US{C.STATE_FIPS}{c}" for c in C.TRAINING_COUNTIES)
    out = {}
    for line in lines[1:]:
        if not line.startswith(want):
            continue
        parts = line.split("|")
        geoid = parts[gi].split("US", 1)[1]
        try:
            v = float(parts[ei])
        except ValueError:
            v = None
        out[geoid] = v if (v is not None and v > 0) else None     # negative codes mean no estimate
    return out


def sensor_tracts(lat, lon) -> list[str | None]:
    polys = geo.shapes(geo.tracts(), "GEOID")
    return geo.assign(lat, lon, polys)
