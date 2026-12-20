"""How long after the day MAIAC aerosol (MCD19A2) reaches NASA's archive, for
the Texas tiles: measured from the public catalogue (CMR), no login.

The preregistration (docs/validation/PREREGISTRATION.md) keeps an input out of
the live map when it arrives more than a day late; this file is where its
latency figure comes from.

    python -m pipeline.validation.satellite_latency [--start 2025-12-01 --end 2026-11-30]

Writes docs/validation/results/satellite_latency.json. For every granule:
hours from the start of its UTC data day to the time it was inserted in the
archive, and from the end of that day.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import urllib.parse
import urllib.request

import numpy as np

from . import analysis, provenance

CMR = "https://cmr.earthdata.nasa.gov/search/granules.umm_json"
TEXAS_BBOX = (-106.65, 25.84, -93.51, 36.50)      # west, south, east, north
USER_AGENT = "validation-script/1.0"


def _tls():
    """Verified TLS with certifi's CA bundle (some Python builds ship none)."""
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def fetch(short_name, version, start, end, bbox=TEXAS_BBOX, page_size=2000):
    params = {"short_name": short_name, "version": version, "page_size": page_size,
              "bounding_box": ",".join("%g" % v for v in bbox),
              "temporal": "%sT00:00:00Z,%sT23:59:59Z" % (start, end)}
    url = CMR + "?" + urllib.parse.urlencode(params)
    items, after = [], None
    while True:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        if after:
            req.add_header("CMR-Search-After", after)
        with urllib.request.urlopen(req, timeout=120, context=_tls()) as r:
            page = json.loads(r.read().decode())
            after = r.headers.get("CMR-Search-After")
        items += page.get("items", [])
        if not page.get("items") or not after or len(items) >= page.get("hits", 0):
            return url, items


def _t(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def latencies(items):
    rows = []
    for it in items:
        u = it["umm"]
        ins = [d["Date"] for d in u.get("ProviderDates", []) if d.get("Type") == "Insert"]
        rng = u.get("TemporalExtent", {}).get("RangeDateTime", {})
        if not ins or "BeginningDateTime" not in rng:
            continue
        day0 = _t(rng["BeginningDateTime"]).replace(hour=0, minute=0, second=0, microsecond=0)
        h = (_t(ins[0]) - day0).total_seconds() / 3600.0
        rows.append({"granule": u.get("GranuleUR"), "day": day0.date().isoformat(),
                     "hours_after_day_start": h, "hours_after_day_end": h - 24.0})
    return rows


def summary(x):
    x = np.asarray(x, float)
    return {"n": int(len(x)), "median": float(np.median(x)), "p10": float(np.percentile(x, 10)),
            "p90": float(np.percentile(x, 90)), "min": float(x.min()), "max": float(x.max()),
            "share_within_24h": float(np.mean(x <= 24.0))}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--start", default="2025-12-01")
    ap.add_argument("--end", default="2026-11-30")
    a = ap.parse_args(argv)
    url, items = fetch("MCD19A2", "061", a.start, a.end)
    rows = latencies(items)
    out = {"written_by": "python -m pipeline.validation.satellite_latency", **provenance.stamp(),
           "retrieved_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "query": url, "product": "MCD19A2 v061 (MAIAC aerosol optical depth, 1 km, daily)",
           "period": [a.start, a.end], "granules_listed": len(items), "granules_used": len(rows),
           "hours_after_day_start": summary([r["hours_after_day_start"] for r in rows]),
           "hours_after_day_end": summary([r["hours_after_day_end"] for r in rows]),
           "definition": "archive Insert time (CMR ProviderDates) minus 00:00 UTC of the data day (start) "
                         "or minus 24:00 UTC of it (end)"}
    p = analysis.write_json(out, "satellite_latency.json")
    s = out["hours_after_day_start"]
    print("%d granules: median %.1f h after the start of the day (p10 %.1f, p90 %.1f, max %.1f); wrote %s"
          % (s["n"], s["median"], s["p10"], s["p90"], s["max"], os.path.relpath(p)))


if __name__ == "__main__":
    main()
