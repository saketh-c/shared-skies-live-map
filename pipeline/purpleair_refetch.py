"""PurpleAir refetch for the repaired training table: plan, quote, and (only
with an explicit flag) fetch.

    python pipeline/purpleair_refetch.py                 # plan + quote, no network, spends nothing
    python pipeline/purpleair_refetch.py --test-one --spend-points          # all five fields, two weeks, one sensor
    python pipeline/purpleair_refetch.py --run legacy --fields atm --spend-points --budget 100000

NOTHING here spends points unless --spend-points is given. Spending points is
Gate A of the validation rebuild: get the owner's approval first.

Why a refetch
    D3  39,101 sensor-days of 2025 were dropped from the table because their
        values were copied from p2_processed.xls and are not raw pm2.5_atm.
        Refetching exactly those sensor-days restores the rows on the raw scale.
    D9  The August refetch stopped at 200 of 505 Texas sensors when the key ran
        out of points. The sensors that were never refetched still carry the
        single blended pm2.5_atm field of the May pull: no A and B channels,
        no cf_1, no onboard humidity, nothing after 2026-05-01.

What is fetched
    Daily averages (average=1440, UTC days), fields per --fields:
        atm       pm2.5_atm_a, pm2.5_atm_b
        full      pm2.5_atm_a, pm2.5_atm_b, pm2.5_cf_1_a, pm2.5_cf_1_b, humidity
    "full" is what a humidity correction (Barkjohn 2021) or a joint analysis
    with CMAQ and satellite data would need.

Cost model
    PurpleAir's published rule (community.purpleair.com/t/api-pricing/4523, read
    2026-12-19): total = endpoint base cost + (sum of the requested fields'
    costs) x rows returned. The history endpoint's base cost is 2 points per
    request. A single-channel field (pm2.5_atm_a, pm2.5_cf_1_b, humidity_a, ...)
    costs 1 point per row; a field that is the average of two channels costs 2
    (temperature is the published example). `humidity` is such an average and its
    cost is not on the public page, so every "full" quote is a range: 5 points
    per row if humidity costs 1, 6 if it costs 2. The authoritative table is in
    the PurpleAir developer dashboard (Billing, Pricing), which needs a login.
    This agrees with what was measured on 2026-08-09, when the key ran dry at
    10,089,488 rows x 6 fields = 60.5M points against a roughly 60M allotment
    (shared-skies-aqnet research/aqnet2/fetch_pa_v4.py).
    History calls have not been measured against the dashboard on THIS account,
    which is what --test-one is for: it fetches a few days of one sensor, reads
    the organization's remaining points before and after when the API exposes
    them, and writes the measured charge to pipeline/purpleair_refetch_test.json.

Outputs
    pipeline/purpleair_refetch_plan.json     the quotes
    pipeline/purpleair_refetch_windows.csv   one row per sensor and purpose
    pipeline/data_pull_cache/purpleair_refetch/<fields>/<sensor>.parquet   (--run)

The READ key comes from the PURPLEAIR_API_KEY environment variable only and is
never printed or written anywhere.
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PIPE = os.path.join(ROOT, "pipeline")
V3 = os.path.join(ROOT, "8-8-26 huge retrain", "dataset", "p2_processed_v3.parquet")
LEGACY = os.path.join(ROOT, "p2_processed.xls")
MEMBERSHIP = os.path.join(ROOT, "8-8-26 huge retrain", "dataset", "sensor_tx_membership.csv")
META = os.path.join(PIPE, "data_pull_cache", "tx_sensors_meta.json")
PLAN = os.path.join(PIPE, "purpleair_refetch_plan.json")
WINDOWS = os.path.join(PIPE, "purpleair_refetch_windows.csv")
TEST_OUT = os.path.join(PIPE, "purpleair_refetch_test.json")
OUT_DIR = os.path.join(PIPE, "data_pull_cache", "purpleair_refetch")
API = "https://api.purpleair.com/v1"
FIELDS = {"atm": ["pm2.5_atm_a", "pm2.5_atm_b"],
          "full": ["pm2.5_atm_a", "pm2.5_atm_b", "pm2.5_cf_1_a", "pm2.5_cf_1_b", "humidity"]}
# Points per row for each field, and the base cost of one history request (see
# "Cost model" above). humidity carries both readings of its cost.
FIELD_COST = {"pm2.5_atm_a": (1, 1), "pm2.5_atm_b": (1, 1), "pm2.5_cf_1_a": (1, 1), "pm2.5_cf_1_b": (1, 1),
              "humidity": (1, 2)}
BASE_COST_PER_REQUEST = 2
PRICING_SOURCE = "https://community.purpleair.com/t/api-pricing/4523 (read 2026-12-19)"
W0, W1 = pd.Timestamp("2021-01-01"), pd.Timestamp("2026-08-08")   # the table's window, end exclusive
MAX_WINDOW_DAYS = 365


def per_row(fields_key: str, high: bool = False) -> int:
    """Points per returned row for a field set (high: the dearer reading of an unconfirmed cost)."""
    return int(sum(FIELD_COST[f][1 if high else 0] for f in FIELDS[fields_key]))


def n_requests(days_in_window) -> int:
    """History requests needed for a window of that many days (one per MAX_WINDOW_DAYS)."""
    return int(np.ceil(np.maximum(np.asarray(days_in_window, float), 1) / MAX_WINDOW_DAYS).sum())


def points(sensor_days: int, requests: int) -> dict:
    """{field set: {"low": points, "high": points}} for that many rows and requests."""
    base = BASE_COST_PER_REQUEST * int(requests)
    return {k: {"low": int(sensor_days) * per_row(k) + base, "high": int(sensor_days) * per_row(k, True) + base}
            for k in FIELDS}
CALL_SLEEP = 1.1
# From the August run's own account ("8-8-26 huge retrain/README.md"): 505 Texas
# sensors and 564,379 sensor-days were selected, 200 sensors and 228,164
# sensor-days landed. The selection file itself stayed on the cluster.
AUGUST_SELECTED = {"sensors": 505, "sensor_days": 564379}
AUGUST_LANDED = {"sensors": 200, "sensor_days": 228164}


class OutOfPoints(SystemExit):
    pass


def _ssl():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


# ── plan ─────────────────────────────────────────────────────────────────────
def build_plan():
    """Returns (plan dict, windows frame). Reads local files only."""
    v3 = pd.read_parquet(V3, columns=["sensor_id", "date", "pm25", "city", "latitude", "longitude"])
    v3["date"] = pd.to_datetime(v3["date"]).dt.normalize()
    v3["sensor_id"] = v3["sensor_id"].astype("int64")
    refetched = v3["city"].eq("")
    leg = pd.read_csv(LEGACY, encoding="utf-8-sig", low_memory=False, usecols=["sensor_id", "date"])
    leg["date"] = pd.to_datetime(leg["date"], errors="coerce").dt.normalize()
    leg = leg.dropna()
    leg["sensor_id"] = leg["sensor_id"].astype("int64")
    leg["legacy"] = True
    v3 = v3.merge(leg, on=["sensor_id", "date"], how="left")
    is_legacy = v3["legacy"].eq(True) & ~refetched

    mem = pd.read_csv(MEMBERSHIP)
    in_tx = dict(zip(pd.to_numeric(mem["sensor_id"], errors="coerce").astype("Int64"), mem["in_tx"].astype(bool)))
    with open(META) as f:
        meta = pd.DataFrame(json.load(f)["sensors"]).set_index("sensor_index")

    rows = []
    # 1. the legacy sensor-days
    g = v3[is_legacy].groupby("sensor_id")["date"].agg(["min", "max", "size"])
    for sid, r in g.iterrows():
        rows.append({"purpose": "legacy", "sensor_id": int(sid), "start": r["min"],
                     "end": r["max"] + pd.Timedelta(days=1), "days_wanted": int(r["size"]),
                     "days_in_window": int((r["max"] - r["min"]).days + 1)})
    # 2. sensors that were never refetched (everything they have came from the May pull)
    new_ids = set(v3.loc[refetched, "sensor_id"])
    old_only = sorted(set(v3["sensor_id"]) - new_ids)
    have = v3[~is_legacy].groupby("sensor_id")["date"].agg(["min", "max", "size"])
    for sid in old_only:
        if sid in meta.index:
            t0 = max(pd.to_datetime(meta.loc[sid, "date_created"], unit="s").normalize(), W0)
            seen = pd.to_datetime(meta.loc[sid, "last_seen"], unit="s").normalize()
            # the metadata is from the May pull: a sensor alive then is assumed alive through the window
            t1 = W1 if seen >= pd.Timestamp("2026-04-24") else min(seen + pd.Timedelta(days=1), W1)
            src = "metadata"
        else:
            t0 = v3.loc[v3.sensor_id == sid, "date"].min()
            t1 = v3.loc[v3.sensor_id == sid, "date"].max() + pd.Timedelta(days=1)
            src = "table dates"
        if t1 <= t0:
            continue
        rows.append({"purpose": "never_refetched", "sensor_id": int(sid), "start": t0, "end": t1,
                     "days_wanted": int(have.loc[sid, "size"]) if sid in have.index else 0,
                     "days_in_window": int((t1 - t0).days), "window_from": src,
                     "in_tx": bool(in_tx.get(sid, True))})
    win = pd.DataFrame(rows)

    leg_w = win[win.purpose == "legacy"]
    nr = win[win.purpose == "never_refetched"]
    # Most legacy sensors were also never refetched, and their legacy window lies
    # inside their never_refetched window: buying both would pay for those days twice.
    both = leg_w.merge(nr[["sensor_id", "start", "end"]], on="sensor_id", suffixes=("", "_nr"))
    inside = both[(both["start"] >= both["start_nr"]) & (both["end"] <= both["end_nr"])]
    overlap = {"legacy_sensors_also_never_refetched": int(len(both)),
               "legacy_windows_inside_the_never_refetched_window": int(len(inside)),
               "legacy_sensor_days_wanted_inside": int(inside["days_wanted"].sum()),
               "legacy_window_days_inside": int(inside["days_in_window"].sum()),
               "legacy_sensors_not_covered": int(len(leg_w) - len(inside)),
               "legacy_sensor_days_wanted_not_covered": int(leg_w["days_wanted"].sum() - inside["days_wanted"].sum()),
               "note": "the two quotes are not additive: a never_refetched run returns these legacy days "
                       "too. --run legacy skips a sensor whose never_refetched file exists; run "
                       "never_refetched first if both are wanted. The never-refetched 'at least' figure "
                       "counts only days already in the table, which excludes these legacy days."}
    remaining_aug = {k: AUGUST_SELECTED[k] - AUGUST_LANDED[k] for k in AUGUST_SELECTED}
    req_leg, req_nr = n_requests(leg_w.days_in_window), n_requests(nr.days_in_window)
    # the August remainder cannot be listed here; allow the table window's full length per sensor
    req_aug = remaining_aug["sensors"] * n_requests([(W1 - W0).days])
    plan = {
        "written_by": "pipeline/purpleair_refetch.py",
        "spends_points": False,
        "cost_model": "points = %d per request + rows x (sum of field costs); 'low' and 'high' differ only "
                      "by the cost of `humidity` (1 or 2 points per row, not on the public pricing page). "
                      "To be confirmed on this account with --test-one before anything larger is fetched."
                      % BASE_COST_PER_REQUEST,
        "pricing_source": PRICING_SOURCE,
        "points_per_row": {k: {"low": per_row(k), "high": per_row(k, True)} for k in FIELDS},
        "field_costs": {f: {"low": c[0], "high": c[1]} for f, c in FIELD_COST.items()},
        "fields": FIELDS,
        "overlap_between_the_two_quotes": overlap,
        "budget_rule": "--budget is a total over every run (ledger file next to the outputs); every request "
                       "sent is counted, also for sensors that PurpleAir refuses part way",
        "quotes": {
            "legacy_sensor_days_only": {
                "what": "the legacy 2025 sensor-days dropped from the table, refetched on the raw scale",
                "sensors": int(len(leg_w)),
                "sensor_days_wanted": int(leg_w.days_wanted.sum()),
                "sensor_days_upper_bound": int(leg_w.days_in_window.sum()),
                "requests": req_leg,
                "points_expected": points(int(leg_w.days_wanted.sum()), req_leg),
                "points_upper_bound": points(int(leg_w.days_in_window.sum()), req_leg),
                "note": "one request window per sensor from its first to its last legacy day; the API "
                        "returns every day the sensor reported in that window, so the charge lies "
                        "between the two figures"},
            "sensors_never_refetched_local_list": {
                "what": "every sensor in the table whose values all come from the May pull",
                "sensors": int(len(nr)), "of_them_in_texas": int(nr.in_tx.sum()),
                "sensor_days_already_in_table": int(nr.days_wanted.sum()),
                "sensor_days_upper_bound": int(nr.days_in_window.sum()),
                "requests": req_nr,
                "points_expected_at_least": points(int(nr.days_wanted.sum()), req_nr),
                "points_upper_bound": points(int(nr.days_in_window.sum()), req_nr),
                "note": "windows run from each sensor's creation to the end of the table window "
                        "(2026-08-07) when it was alive at the May pull; a sensor reports on fewer "
                        "days than its window has, so the real charge is below the upper bound"},
            "august_plan_remainder": {
                "what": "the August selection that never landed, from that run's own README",
                "sensors": remaining_aug["sensors"], "sensor_days": remaining_aug["sensor_days"],
                "requests_at_most": req_aug,
                "points": points(remaining_aug["sensor_days"], req_aug),
                "note": "the selection file stayed on the cluster, so these exact sensors cannot be "
                        "listed here; rebuilding the list needs one metadata call (a few thousand "
                        "points) or the file. The local list above is the part of it this repo can name."},
        },
    }
    return plan, win


def write_plan():
    plan, win = build_plan()
    with open(PLAN, "w") as f:
        json.dump(plan, f, indent=2)
    out = win.copy()
    out["start"] = out["start"].dt.strftime("%Y-%m-%d")
    out["end"] = out["end"].dt.strftime("%Y-%m-%d")
    out.to_csv(WINDOWS, index=False)
    return plan, win


# ── the API (only reached with --spend-points) ───────────────────────────────
def _key():
    key = os.environ.get("PURPLEAIR_API_KEY", "").strip()
    if not key:
        raise SystemExit("PURPLEAIR_API_KEY is not set (the key is read from the environment only)")
    return key


def api_get(path, params, key, opener=None):
    """One GET. Returns parsed JSON, or None for a 4xx that will not get better
    (sensor gone or private). Halts on 401/402/403."""
    opener = opener or urllib.request.urlopen      # looked up at call time, so a test can replace it
    url = "%s/%s?%s" % (API, path, urllib.parse.urlencode(params))
    req = urllib.request.Request(url, headers={"X-API-Key": key})
    for attempt in range(5):
        try:
            with opener(req, timeout=120, context=_ssl()) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 402:
                raise OutOfPoints("PurpleAir says the key is out of points (402). Nothing was marked "
                                  "done for this sensor; add points and rerun.")
            if e.code in (401, 403):
                raise SystemExit("PurpleAir rejected the key (HTTP %d)." % e.code)
            if e.code == 429 or e.code >= 500:
                time.sleep(20 * (attempt + 1))
                continue
            return None
        except (urllib.error.URLError, TimeoutError):
            time.sleep(10 * (attempt + 1))
    raise RuntimeError("PurpleAir call kept failing: %s" % path)


def remaining_points(key, opener=None):
    """The organization's remaining points, or None if the API does not say."""
    try:
        j = api_get("organization", {}, key, opener)
    except RuntimeError:
        return None
    if not isinstance(j, dict):
        return None
    for k in ("remaining_points", "points_remaining"):
        if k in j:
            return int(j[k])
    return None


def fetch_sensor(sensor_id, start, end, fields, key, opener=None, sleep=CALL_SLEEP):
    """Daily averages for one sensor over [start, end). Returns (frame, rows).

    The frame's attrs say what happened: "requests" (history requests that were
    sent, each of which may have been charged) and "complete" (False when a
    later request was refused or kept failing; the rows already received are
    still returned, because they were paid for). (None, 0) only when the very
    first request was refused: the sensor is gone or private.
    """
    chunks, cur, requests, complete, why = [], pd.Timestamp(start), 0, True, None
    end = pd.Timestamp(end)
    while cur < end:
        nxt = min(cur + pd.Timedelta(days=MAX_WINDOW_DAYS), end)
        requests += 1
        try:
            j = api_get("sensors/%d/history" % sensor_id,
                        {"start_timestamp": int(cur.tz_localize("UTC").timestamp()),
                         "end_timestamp": int(nxt.tz_localize("UTC").timestamp()),
                         "average": 1440, "fields": ",".join(fields)}, key, opener)
        except RuntimeError as e:            # kept failing; OutOfPoints and a rejected key still halt
            j, why = None, str(e)
        if j is None:
            if not chunks and requests == 1 and why is None:
                return None, 0
            complete, why = False, why or "a later request was refused"
            break
        if j.get("data"):
            chunks.append(pd.DataFrame(j["data"], columns=j["fields"]))
        cur = nxt
        if sleep:
            time.sleep(sleep)
    if chunks:
        df = pd.concat(chunks, ignore_index=True)
        df["date"] = pd.to_datetime(df["time_stamp"], unit="s", utc=True).dt.tz_convert(None).dt.normalize()
        df["sensor_id"] = int(sensor_id)
        df = df.sort_values("date").reset_index(drop=True)
    else:
        df = pd.DataFrame(columns=["time_stamp"] + list(fields))
    df.attrs.update({"requests": requests, "complete": complete, "why_incomplete": why})
    return df, int(len(df))


def test_one(sensor_id=None, days=14, fields_key="full", opener=None):
    """Fetch a few days of one sensor and measure what the account was charged."""
    key = _key()
    plan, win = build_plan()
    if sensor_id is None:
        sensor_id = int(win[win.purpose == "legacy"].sort_values("days_wanted").iloc[-1].sensor_id)
    fields = FIELDS[fields_key]
    start = pd.Timestamp("2025-06-01")
    before = remaining_points(key, opener)
    df, rows = fetch_sensor(sensor_id, start, start + pd.Timedelta(days=days), fields, key, opener)
    time.sleep(5 if opener is None else 0)      # let the balance settle on the real API
    after = remaining_points(key, opener)
    reqs = int(df.attrs.get("requests", n_requests([days]))) if df is not None else 1
    model = {"low": rows * per_row(fields_key) + BASE_COST_PER_REQUEST * reqs,
             "high": rows * per_row(fields_key, True) + BASE_COST_PER_REQUEST * reqs}
    out = {"written_by": "pipeline/purpleair_refetch.py --test-one", "sensor_id": sensor_id,
           "window": [str(start.date()), str((start + pd.Timedelta(days=days)).date())],
           "fields": fields, "rows_returned": rows, "history_requests": reqs,
           "points_by_the_cost_model": model,
           "remaining_points_before": before, "remaining_points_after": after,
           "points_charged_measured": (before - after) if before is not None and after is not None else None,
           "note": "if the two 'remaining' values are null the API did not expose the balance: read "
                   "the charge off the PurpleAir dashboard instead. The balance calls themselves may "
                   "cost a point or two each, so compare with a little slack."}
    if out["points_charged_measured"] is not None and rows:
        out["measured_points_per_row"] = (out["points_charged_measured"] - BASE_COST_PER_REQUEST * reqs) / rows
        out["cost_model_holds"] = bool(model["low"] <= out["points_charged_measured"] <= model["high"] + 6)
    with open(TEST_OUT, "w") as f:
        json.dump(out, f, indent=2)
    return out


def _ledger_path():
    return os.path.join(OUT_DIR, "ledger.json")


def read_ledger():
    """Points spent so far by the cost model, over every earlier --run."""
    try:
        with open(_ledger_path()) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"points_by_the_cost_model": 0, "runs": []}


def _write_ledger(led):
    os.makedirs(OUT_DIR, exist_ok=True)
    tmp = _ledger_path() + ".tmp"
    with open(tmp, "w") as f:
        json.dump(led, f, indent=2)
    os.replace(tmp, _ledger_path())


def run(purpose, fields_key, budget, opener=None, sleep=CALL_SLEEP):
    """Fetch every planned window for one purpose.

    --budget is the most this tool may spend IN TOTAL, over this and every
    earlier run: the running total is kept in a ledger file next to the
    outputs. Every request that was sent is counted, whether or not the sensor
    finished. A sensor whose file exists is skipped; so is one that PurpleAir
    refused (a marker file is written), and, for the legacy purpose, one whose
    never_refetched file already covers the same days.
    """
    key = _key()
    _, win = build_plan()
    todo = win[win.purpose == purpose]
    fields = FIELDS[fields_key]
    out_dir = os.path.join(OUT_DIR, fields_key)
    os.makedirs(out_dir, exist_ok=True)
    led = read_ledger()
    before = int(led["points_by_the_cost_model"])
    spent = done = refused = 0

    def charge(rows, requests):
        nonlocal spent
        spent += rows * per_row(fields_key, True) + BASE_COST_PER_REQUEST * requests
        led["points_by_the_cost_model"] = before + spent
        _write_ledger(led)                   # after every sensor, so a crash loses nothing

    for r in todo.itertuples(index=False):
        dest = os.path.join(out_dir, "%s_%d.parquet" % (purpose, r.sensor_id))
        if os.path.exists(dest) or os.path.exists(dest + ".refused.json"):
            continue
        if purpose == "legacy" and os.path.exists(os.path.join(out_dir, "never_refetched_%d.parquet" % r.sensor_id)):
            continue                         # that file holds these days already
        worst = r.days_in_window * per_row(fields_key, True) + BASE_COST_PER_REQUEST * n_requests([r.days_in_window])
        if before + spent + worst > budget:
            print("[refetch] stopping: the next sensor could cost %d points and %d of the %d budget "
                  "is spent (%d of it in earlier runs)" % (worst, before + spent, budget, before))
            break
        df, rows = fetch_sensor(r.sensor_id, r.start, r.end, fields, key, opener, sleep)
        if df is None:
            charge(0, 1)                     # the refused request may still have cost its base points
            with open(dest + ".refused.json", "w") as f:
                json.dump({"sensor_id": int(r.sensor_id), "why": "gone or private"}, f)
            refused += 1
            print("[refetch] sensor %d: gone or private, skipped" % r.sensor_id)
            continue
        charge(rows, int(df.attrs.get("requests", n_requests([r.days_in_window]))))
        complete = bool(df.attrs.get("complete", True))
        target = dest if complete else dest + ".partial"
        tmp = target + ".tmp"
        df.to_parquet(tmp, index=False)
        os.replace(tmp, target)
        if not complete:
            with open(dest + ".refused.json", "w") as f:
                json.dump({"sensor_id": int(r.sensor_id), "why": df.attrs.get("why_incomplete"),
                           "rows_kept_in": os.path.basename(target)}, f)
            refused += 1
            print("[refetch] sensor %d: stopped part way (%s); %d rows kept" %
                  (r.sensor_id, df.attrs.get("why_incomplete"), rows))
            continue
        done += 1
        if done % 20 == 0:
            print("[refetch] %d sensors, about %d points by the cost model" % (done, spent), flush=True)
    led.setdefault("runs", []).append({"purpose": purpose, "fields": fields_key, "sensors_fetched": done,
                                       "sensors_refused_or_incomplete": refused, "points_by_the_cost_model": spent})
    _write_ledger(led)
    return {"purpose": purpose, "fields": fields, "sensors_fetched": done,
            "sensors_refused_or_incomplete": refused, "points_by_the_cost_model": spent,
            "points_by_the_cost_model_all_runs": before + spent}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--test-one", action="store_true", help="measure the charge on one sensor")
    ap.add_argument("--run", choices=["legacy", "never_refetched"])
    ap.add_argument("--fields", choices=list(FIELDS), default=None,
                    help="default: full for --test-one (it is the only way to measure what `humidity` "
                         "costs), atm for --run")
    ap.add_argument("--sensor", type=int)
    ap.add_argument("--budget", type=int, default=0,
                    help="most points --run may spend IN TOTAL over this and earlier runs, by the cost model")
    ap.add_argument("--spend-points", action="store_true",
                    help="required for anything that calls PurpleAir (Gate A: owner approval first)")
    a = ap.parse_args(argv)
    plan, win = write_plan()
    q = plan["quotes"]
    print("PurpleAir refetch quote (no points spent by printing this)")
    print("  1. legacy sensor-days only: %d sensor-days on %d sensors" %
          (q["legacy_sensor_days_only"]["sensor_days_wanted"], q["legacy_sensor_days_only"]["sensors"]))
    def rng(d):
        return "%d" % d["low"] if d["low"] == d["high"] else "%d to %d" % (d["low"], d["high"])
    print("  cost model: %s" % plan["cost_model"])
    for k in FIELDS:
        print("       %-4s (%d fields): %s points expected, at most %s" %
              (k, len(FIELDS[k]), rng(q["legacy_sensor_days_only"]["points_expected"][k]),
               rng(q["legacy_sensor_days_only"]["points_upper_bound"][k])))
    print("  2. the August plan's remainder: %d sensors, %d sensor-days" %
          (q["august_plan_remainder"]["sensors"], q["august_plan_remainder"]["sensor_days"]))
    for k in FIELDS:
        print("       %-4s (%d fields): %s points" % (k, len(FIELDS[k]), rng(q["august_plan_remainder"]["points"][k])))
    nr = q["sensors_never_refetched_local_list"]
    print("     of which this repo can list %d sensors (%d in Texas): at least %d sensor-days, at most %d" %
          (nr["sensors"], nr["of_them_in_texas"], nr["sensor_days_already_in_table"], nr["sensor_days_upper_bound"]))
    for k in FIELDS:
        print("       %-4s (%d fields): at least %s points, at most %s" %
              (k, len(FIELDS[k]), rng(nr["points_expected_at_least"][k]), rng(nr["points_upper_bound"][k])))
    print("wrote %s and %s" % (os.path.relpath(PLAN, ROOT), os.path.relpath(WINDOWS, ROOT)))
    if not (a.test_one or a.run):
        return 0
    if not a.spend_points:
        print("\nNot calling PurpleAir: --spend-points was not given.")
        return 2
    if a.test_one:
        print(json.dumps(test_one(a.sensor, fields_key=a.fields or "full"), indent=2))
    if a.run:
        if a.budget <= 0:
            raise SystemExit("--run needs --budget POINTS")
        print(json.dumps(run(a.run, a.fields or "atm", a.budget), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
