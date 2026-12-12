#!/usr/bin/env python3
"""Build the saved copy of the map that the website shows while the backend wakes.

Render's free instance sleeps and restarts, and a cold start (boot, model load,
first compute) takes minutes. The website does not wait for it: when the API
has not answered within a few seconds, frontend/src/App.jsx loads this saved
copy, labels it with its time, and swaps in live data as soon as the backend
answers. The tract shapes need no copy: the website reads
backend/static/texas_all_tracts.geojson from the repo, the same file the
backend serves.

.github/workflows/map-snapshot.yml runs this, then points the map-snapshot tag
at a commit holding only the file written here:
  predictions.json  /api/texas/predictions exactly as the backend served it

Exits non-zero, so nothing is published and the previous copy stays up, when
the backend never answers in the retry window or serves a batch that is
incomplete or not built from live sensors.

Standard library only. Local use (macOS python.org builds may need
SSL_CERT_FILE=/etc/ssl/cert.pem):
  python3 scripts/build_map_snapshot.py --out-dir /tmp/map-snapshot
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from datetime import datetime

API = "https://shared-skies-backend.onrender.com"
MIN_TRACTS = 6000  # Texas has 6,896 tracts; anything far short is a broken batch


def fetch_predictions(max_wait_s: float) -> bytes:
    """GET /api/texas/predictions, retrying while a sleeping backend boots."""
    deadline = time.monotonic() + max_wait_s
    attempt = 0
    while True:
        attempt += 1
        try:
            req = urllib.request.Request(
                f"{API}/api/texas/predictions",
                headers={"User-Agent": "shared-skies-map-snapshot"},
            )
            with urllib.request.urlopen(req, timeout=180) as resp:
                return resp.read()
        except Exception as e:  # network error, timeout or HTTP error
            left = deadline - time.monotonic()
            print(f"attempt {attempt}: {e}; {max(0, left):.0f}s left", flush=True)
            if left <= 0:
                raise SystemExit("backend never answered; keeping the previous copy")
            time.sleep(min(20, max(1, left)))


def check_predictions(raw: bytes) -> dict:
    data = json.loads(raw)
    tracts = data.get("tracts")
    if not isinstance(tracts, list) or len(tracts) < MIN_TRACTS:
        raise SystemExit(f"only {len(tracts or [])} tracts; keeping the previous copy")
    valued = sum(
        1 for t in tracts
        if isinstance(t, dict) and t.get("geoid")
        and isinstance(t.get("pm25"), (int, float))
    )
    if valued < 0.99 * len(tracts):
        raise SystemExit(f"only {valued}/{len(tracts)} tracts have a value; keeping the previous copy")
    try:
        datetime.fromisoformat(data["generated_at"])
    except Exception:
        raise SystemExit("missing or unreadable generated_at; keeping the previous copy")
    if not (data.get("data_sources") or {}).get("using_live_neighbors"):
        # A batch built without live PurpleAir data is the climatology fallback;
        # the copy already published is more useful than that.
        raise SystemExit("batch was not built from live sensors; keeping the previous copy")
    return data


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--max-wait-s", type=float, default=600)
    args = ap.parse_args()

    raw = fetch_predictions(args.max_wait_s)
    data = check_predictions(raw)

    os.makedirs(args.out_dir, exist_ok=True)
    with open(os.path.join(args.out_dir, "predictions.json"), "wb") as f:
        f.write(raw)
    print(f"saved {len(data['tracts'])} tracts generated at {data['generated_at']}")


if __name__ == "__main__":
    sys.exit(main())
