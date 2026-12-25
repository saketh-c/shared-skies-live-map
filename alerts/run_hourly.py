"""The hourly alert engine (spec Phase 2). Runs in GitHub Actions, never in the web service.

    python -m alerts.run_hourly                         # one hourly run
    python -m alerts.run_hourly --force-test-alert 75212   # one sample alert to ALERTS_TEST_INBOX only

Each run:
 1. Fetch the newest hourly values (PurpleAir Get Sensor History, average=60,
    fields pm2.5_cf_1_a, pm2.5_cf_1_b, humidity) for the sensors the ZIP index
    uses and their neighbors within 10 km, only the hours not stored yet, and
    keep 7 days in `sensor_hourly`. (PurpleAir's multi-sensor 60-minute fields
    are running averages of the ATM variant for outdoor sensors, not cf_1, so
    the model's inputs need the per-sensor history call.) One sensor's failure
    does not stop the others, and no sensor is started after FETCH_BUDGET_S (5
    minutes); a request is not tried again after a 30-second timeout. The
    sensors take turns, the ZIP index's own before their neighbors
    (fetch_order, with the order kept in `sensor_fetch_tries`): the ZIP
    index's sensors that a fetch cut short skipped come first the next hour,
    and a sensor that fails every hour takes only its turn. The neighbors get
    only the time the ZIP index's sensors leave, so while those fill the 5
    minutes (PurpleAir slow, or a few of them failing slowly every hour), no
    neighbor is read. If no sensor could be read, PurpleAir says the account
    is out of points, or the fetch was cut short, the hour goes on with the
    readings already stored and the run exits with code 1 (fetch_problem). So
    does an hour in which no sensor the ZIP codes use is current.
 2. Clean, correct, NowCast and build features with alerts.features (the same
    code as training), then predict calibrated probabilities (`forecasts`) for
    the sensors the ZIP index uses (the others are read only as their
    neighbors). If the model cannot be used, forecast alerts are off for the
    hour, the alerts from current readings still run, and the run exits with
    code 1.
 3. Stale rule: a sensor whose latest valid hour is more than 2 hours old is
    ignored; a ZIP with no fresh sensor gets "No current data" and no alert.
    A sensor with a broken channel keeps going stale when the air gets worse:
    the log names those (failing_sensors), so the ZIP index can drop them.
 4. Per ZIP (its sensors: inside it or within 1.5 km, else the nearest one):
    level 1 (orange) if any sensor's probability >= the threshold or any
    NowCast >= 35.5; level 2 (red, or purple at 125.5) if any NowCast >= 55.5
    (the sensor-first rule only, see DIFFERENCES_FROM_SPEC.md). The highest
    level that fires is sent, unless the pause (5) holds it back. The ZIP codes
    with the worst air come first (urgency).
 5. The pause: after an alert, the ZIP's next one waits 6 hours, unless the air
    is worse than that alert said (orange now after only a chance of it, then
    red, purple, Hazardous), or a sensor shows bad air after the note that the
    alert is over (pause). During the pause, the air now still goes to each
    subscriber whose emails so far said less than that: one failed, or went out
    in a milder hour, or they confirmed after it. After an alert, one note that
    it is over ("improving"), to those who were sent an alert, once every fresh
    sensor of the ZIP has stayed below 35.5 for 2 straight hours.
 6. Idempotent: the key (zip, level, hour) is unique, and an email that went out
    is never sent again. One that failed is tried again by a second run of the
    hour and by the next hours' runs: an alert while it is open, the note that
    it is over for NOTE_TRIES_H hours. (Two runs at the same time could both
    send: the workflow's concurrency group keeps them apart.)
 7. Messages (alerts.messages) once per ZIP and level, both languages; emails
    (alerts.emailer) only to confirmed subscribers of that ZIP and level, and
    only as config allows (dry run by default; then the test inbox only).
    Once the hour's emails have taken SEND_BUDGET_S (5 minutes) to send in
    all, the later ones are not sent (SendGuard), and once its calls to Claude
    fail or take 5 minutes in all, its later messages use the templates. Both
    also stop RUN_BUDGET_S (11 minutes) after the run started. A
    subscription that cannot be read is skipped with a log line that names
    only the ZIP code; the other subscribers still get the email, and the
    skipped one does not make the ZIP or the run fail.
 8. `alert_status` for every ZIP, read by the Alerts tab.
 9. One ZIP's failure does not stop the others. It is logged by ZIP code,
    exception name and place in our code only (never the exception's message,
    which could quote an address or a token) and listed in the summary's
    "errors", and the ZIP still gets a status when one can be written: its
    current readings, else "No current data". Inside a ZIP, an email that
    cannot be prepared or sent does not stop the others: it is recorded in
    `sends` with status "error" and counted as failed in the done line (one
    that raised is also logged, by ZIP code and exception name), the ZIP is
    not listed as failed for it, and the run exits with code 1. A send that
    cannot be recorded, or a message log row that cannot be written, does not
    stop the emails either, but then the ZIP is listed as failed. A ZIP listed as failed makes the run
    exit with code 1, so GitHub marks it failed. A failure before the ZIP loop
    (static files, database, forecast) stops the run; once the database is
    open and its tables are made, the housekeeping below still runs first.
    Such a failure, and an error in --force-test-alert, end with exit code 1:
    in GitHub Actions main() logs one line with the exception's name and its
    place in our code, never its message (a database error can name the host
    and the database user); anywhere else the error is raised, so the person
    running the job sees the full traceback. A KeyboardInterrupt (Ctrl-C, or a
    SIGINT, which a cancelled job can get) still stops the job, but in GitHub
    Actions its traceback leaves out any error it interrupted.
10. Housekeeping, each step on its own: readings are deleted after 7 days,
    forecasts after 90 days, and sign-ups still unconfirmed 7 days after their
    last confirmation email; sign-up records lose their IP hash after an hour
    and are deleted after a day. A failed step is logged by name, the other
    steps still run, and the run exits with code 1.
11. The done line, the run's last log line, has counts only: alerts,
    improving notes, ZIPs without data or with errors, the hour's emails
    across all ZIPs (dry run, sent, blocked, failed) and the rows each
    housekeeping step changed. In GitHub Actions the step that deletes
    unconfirmed sign-ups is named without its count (the summary still has
    it): 7 days after someone signs up another person's address, that count
    would show whether the address was new or unconfirmed (deleted) or
    already confirmed (not deleted). When the run exits with code 1, main()
    then logs one more line naming the ZIP codes and steps that failed. No log
    line of this module holds a subscriber's email address (not even masked),
    a token or a subscription id.

GitHub Actions is told apart by alerts.emailer.in_github_actions(): this
repository is public, so its Actions logs are too.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from . import config as C
from . import features as F
from . import weather as W
from .aqi import aqi as aqi_index, category
from .emailer import in_github_actions
from .templates import level_for_nowcast

FETCH_HOURS = 14            # NowCast and lags need 12 hours; one more for the 1-hour change and slack
# PurpleAir has an hour for every sensor only some minutes after it ends, and asked too early it can go on
# giving its empty answer for a while. So an hour counts as complete only SETTLE_S after its end. The regular
# run comes at 7 minutes past the hour, but one that GitHub's own schedule starts can come at any minute.
SETTLE_S = 360
NOTE_TRIES_H = 6            # for so many hours a note that an alert is over is sent to those whose email failed
# The hourly PurpleAir fetch starts no new sensor after FETCH_BUDGET_S. Each request waits at most
# FETCH_TIMEOUT_S for an answer and is not tried again after a timeout; a 429 or 5xx answer, or a
# network error other than a timeout, is tried twice more, after FETCH_RETRY_DELAYS (the history
# download keeps PurpleAir's six retries), and any other error answer is not tried again. So an
# outage cannot hold the job past its 20-minute limit: the hour goes on with the readings already
# stored.
FETCH_BUDGET_S = 300
FETCH_RETRY_DELAYS = (2, 4)
FETCH_TIMEOUT_S = 30.0
# Once the hour's emails have taken SEND_BUDGET_S to send in all, the rest are not sent (SendGuard).
SEND_BUDGET_S = 300
# RUN_BUDGET_S after the run starts it makes no more calls to Claude and sends no more emails
# (CallGuard and SendGuard deadlines), so even when PurpleAir, Open-Meteo, Claude and Resend are
# all slow at once the run ends within about 13 minutes, inside the job's 20-minute limit with its
# setup steps.
RUN_BUDGET_S = 660
FORECAST_KEEP_DAYS = 90     # forecasts older than this are deleted, so the table stays small
SAMPLE_PROB = 0.6           # the chance shown in a --force-test-alert sample (marked [Test])
SEVERITY = {"orange": 1, "red": 2, "purple": 3}     # the alert levels; severity() adds Hazardous air
ZIP_RE = re.compile(r"^\d{5}$")
EMAIL_STATUSES = ("dry_run", "sent", "blocked_not_test_inbox", "error")   # what alerts.emailer.send returns


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] {msg}", flush=True)


def iso(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def plural_emails(n: int) -> str:
    """'1 email', '3 emails'."""
    return f"{n} email{'' if n == 1 else 's'}"


# ── Static inputs ────────────────────────────────────────────────────────────
def load_static() -> dict:
    zi = json.loads((C.STATIC / "zip_index.json").read_text())
    sens = json.loads((C.STATIC / "sensors.json").read_text())
    fetched = int(datetime.fromisoformat(sens["fetched_at_utc"]).timestamp())
    cut = fetched - zi["rules"]["active_days"] * 86400
    active = [s for s in sens["sensors"] if s.get("two_channel", True) and (s.get("last_seen") or 0) >= cut]
    return {"zip_index": zi, "active": {s["sensor_index"]: s for s in active}}


def zip_sensors(z: dict) -> list[int]:
    return [z["nearest"]["sensor_index"]] if z["uses_nearest"] else list(z["sensors"])


def core_sensors(static: dict) -> list[int]:
    """The active sensors the ZIP index uses: a ZIP's own sensors, or its nearest one."""
    zi, act = static["zip_index"], static["active"]
    core = {s for z in zi["zips"].values() for s in zip_sensors(z)} | {int(k) for k in zi["sensors"]}
    return sorted(s for s in core if s in act)


def fetch_set(static: dict) -> list[int]:
    """The ZIP index's sensors and every active sensor within 10 km of them (their neighbors)."""
    act = static["active"]
    core = core_sensors(static)
    ids = sorted(act)
    lat = np.array([act[i]["lat"] for i in ids])
    lon = np.array([act[i]["lon"] for i in ids])
    d, _ = F.neighbor_geometry(lat, lon)
    pos = {s: i for i, s in enumerate(ids)}
    keep = set(core)
    for s in core:
        keep |= {ids[j] for j in np.flatnonzero(d[pos[s]] <= C.UPWIND_KM)}
    return sorted(keep)


# ── Fetching ─────────────────────────────────────────────────────────────────
def _reading(value) -> float | None:
    """A reading as it is stored (as db._num makes it): a float, or None for a missing value, NaN
    or infinity. A value that is not a number raises ValueError or TypeError."""
    if value is None:
        return None
    x = float(value)
    return x if math.isfinite(x) else None


def sensors_text(n: int) -> str:
    """'1 sensor was', '6 sensors were'."""
    return f"{n} sensor was" if n == 1 else f"{n} sensors were"


def fetch_order(due: list[tuple[int, int]], core: set[int] | None, tries: dict[int, int]) -> list[tuple[int, int]]:
    """The order in which the hour tries its due sensors, given as (sensor, first hour it is
    missing) pairs: the sensors the ZIP index uses (`core`; None counts every sensor as one) before
    the ones read only as their neighbors, and within each group the sensor tried longest ago first
    (`tries`: sensor -> the number of its last try, from db.sensor_fetch_tries; fetch_new_hours
    numbers its tries in the order it makes them), with the sensors never tried before the others
    and then by sensor number.

    Every sensor tried, whether it was read or not, goes to the end of its group, so the sensors of
    a group take turns: when the fetch reaches FETCH_BUDGET_S and skips the rest, the ones it
    skipped come first in their group the next hour, and a sensor whose requests fail every hour
    takes only its turn. (Ordering by the latest reading stored instead would put such a sensor
    first every hour, and a few of them could use the whole limit hour after hour, so that no other
    sensor was read.) The ZIP codes' status needs the ZIP index's sensors, while their neighbors
    only feed the forecast's neighbor features, so the neighbors get only the time the ZIP index's
    sensors leave: none while those fill the limit (PurpleAir slow, or a few of them failing slowly
    every hour), and every such hour fails the run (fetch_problem). In that case, one turn over all
    the sensors together would keep the neighbors read as long as PurpleAir is fast enough for that
    turn to reach every sensor at least every other hour, but it would read each of the ZIP index's
    sensors less often, so once PurpleAir is slower than that, or in the hour after a scheduled run
    is skipped, more of them would go out of date or miss 2 of the last 3 hours (leaving them
    without a NowCast), and more ZIP codes would usually show "No current data"."""
    def key(item: tuple[int, int]):
        sid = item[0]
        return (core is not None and sid not in core, sid in tries, tries.get(sid, 0), sid)
    return sorted(due, key=key)


def fetch_new_hours(db, sensors: list[int], t_now: int, clock=time.monotonic,
                    core: set[int] | None = None) -> dict:
    """Request only the hours each sensor is missing, up to hour t_now (inclusive), in fetch_order
    (`core`: the sensors the ZIP index uses), and store the order of this hour's tries for the next
    hour (db.record_sensor_fetch_tries).

    Returns counts: "calls" (sensors read), "rows" (rows stored), "failed" and "skipped" (sensors
    not read because the fetch ran out of time), and "out_of_points" (True if PurpleAir said the
    account is out of points). One sensor's failure (a PurpleAir error, a timeout or another
    network error, an answer that cannot be read or holds a value that is not a number) is logged
    by sensor number and does not stop the others; the readings of every sensor read are stored.
    "Out of points" stops the fetch. No sensor is started once FETCH_BUDGET_S have passed (`clock`
    is time.monotonic, replaceable in tests), though the one in progress still finishes: each
    request waits at most FETCH_TIMEOUT_S for an answer and is not tried again after a timeout,
    and a 429 or 5xx answer, or a network error other than a timeout, is tried twice more, after
    2 and 4 seconds. So the fetch ends within about 7 minutes; the hour then goes on with the
    readings already stored, and a sensor whose latest reading is more than 2 hours old counts as
    stale."""
    from . import purpleair as pa
    latest = db.latest_sensor_hours()
    tries = db.sensor_fetch_tries()
    first_try = max(tries.values(), default=-1) + 1           # this hour's tries are numbered from here
    stats = {"calls": 0, "rows": 0, "failed": 0, "skipped": 0, "out_of_points": False}
    due = [(sid, max(latest.get(sid, 0) + 3600, t_now - (FETCH_HOURS - 1) * 3600)) for sid in sensors]
    due = fetch_order([(sid, start) for sid, start in due if start <= t_now], core, tries)
    deadline = clock() + FETCH_BUDGET_S
    rows_all, tried = [], []
    for k, (sid, start) in enumerate(due):
        if clock() >= deadline:
            stats["skipped"] = len(due) - k
            log(f"PurpleAir: the fetch reached its {FETCH_BUDGET_S // 60}-minute limit; "
                f"{sensors_text(stats['skipped'])} not read this hour")
            break
        tried.append((sid, first_try + k))                     # read or not, it goes to the end of its group
        try:
            payload = pa.history(sid, start, t_now + 3600, use_cache=False, retry_delays=FETCH_RETRY_DELAYS,
                                 timeout=FETCH_TIMEOUT_S, retry_timeouts=False)
            fields = payload.get("fields") or []
            got = []
            for row in payload.get("data") or []:
                r = dict(zip(fields, row))
                # Converted here, so a value that is not a number fails this sensor only.
                got.append({"sensor_index": sid, "time_utc": int(r["time_stamp"]) // 3600 * 3600,
                            "pm25_cf_1_a": _reading(r.get("pm2.5_cf_1_a")),
                            "pm25_cf_1_b": _reading(r.get("pm2.5_cf_1_b")),
                            "humidity": _reading(r.get("humidity"))})
        except pa.OutOfPoints:
            log("PurpleAir says the account is out of points; stopping the fetch")
            stats["failed"] += 1
            stats["out_of_points"] = True
            break
        except pa.PurpleAirError as e:
            log(f"sensor {sid}: fetch failed ({e})")
            stats["failed"] += 1
            continue
        except Exception as e:                   # an answer that cannot be read: this sensor only
            log(f"sensor {sid}: fetch failed ({type(e).__name__})")
            stats["failed"] += 1
            continue
        stats["calls"] += 1
        rows_all += got
    stats["rows"] = db.upsert_sensor_hourly(rows_all) if rows_all else 0
    db.record_sensor_fetch_tries(tried)
    return stats


def fetch_problem(stats: dict) -> str | None:
    """Why the hour's fetch counts as failed, or None. It fails when PurpleAir says the account is
    out of points, when there were sensors to read and not one could be read (a revoked or wrong
    key, or PurpleAir down), and when the fetch reached FETCH_BUDGET_S before every sensor was
    tried (PurpleAir very slow). The hour still goes on with the readings already stored, and
    main() then exits with code 1, so GitHub marks the run failed: otherwise ZIP codes would turn
    "No current data" a few hours later with every run marked as passed."""
    if stats.get("out_of_points"):
        return "PurpleAir says the account is out of points"
    failed, skipped = stats["failed"], stats.get("skipped") or 0
    if stats["calls"] == 0 and failed:
        not_tried = f", {skipped} not tried in time" if skipped else ""
        return f"no sensor could be read from PurpleAir this hour ({failed} failed{not_tried})"
    if skipped:
        return (f"the PurpleAir fetch reached its {FETCH_BUDGET_S // 60}-minute limit, so "
                f"{sensors_text(skipped)} not read this hour")
    return None


def failing_sensors(db, sensors: list[int], t_now: int) -> dict[int, tuple[int, int]]:
    """The sensors of `sensors` whose hours mostly failed the cleaning rules when the air was not
    clean, in the days of readings the database keeps (C.SENSOR_HOURLY_KEEP_DAYS, up to hour t_now):
    {sensor: (those hours, how many of them passed)}. The ZIP index leaves out the sensors that did
    so in the history (alerts.zips), but it cannot know of one that broke later."""
    n = C.SENSOR_HOURLY_KEEP_DAYS * 24
    first = t_now - (n - 1) * 3600
    col = {s: j for j, s in enumerate(sensors)}
    a, b = np.full((n, len(sensors)), np.nan), np.full((n, len(sensors)), np.nan)
    for r in db.sensor_hourly_since(first):
        i, j = (int(r["time_utc"]) - first) // 3600, col.get(int(r["sensor_index"]))
        if j is not None and i < n:
            a[i, j], b[i, j] = (np.nan if r[k] is None else float(r[k]) for k in ("pm25_cf_1_a", "pm25_cf_1_b"))
    pm = F.clean_and_correct(a, b, np.full(a.shape, 50.0), np.nan)["pm"]   # which humidity makes no difference here
    hours, passed = F.not_clean_hours(a, b, pm)
    return {int(sensors[j]): (int(hours[j]), int(passed[j])) for j in np.flatnonzero(F.mostly_fails(hours, passed))}


def log_failing_sensors(db, sensors: list[int], t_now: int) -> None:
    """Name the failing_sensors in the log. This check must never stop the hour's alerts."""
    try:
        failing = failing_sensors(db, sensors, t_now)
    except Exception as e:
        log(f"the check for broken sensors failed ({type(e).__name__})")
        return
    if failing:
        log(f"broken sensors: of the hours when their air was not clean in the last {C.SENSOR_HOURLY_KEEP_DAYS} days, "
            f"most failed the cleaning rules (see 'When a sensor breaks' in alerts/README.md): "
            + ", ".join(f"{s} ({passed} of {hours} hours passed)" for s, (hours, passed) in failing.items()))


# ── Forecast ─────────────────────────────────────────────────────────────────
def load_model():
    import joblib
    import lightgbm as lgb
    meta = json.loads((C.MODELS / "forecast_v1_meta.json").read_text())
    if meta["features"] != list(F.FEATURES):
        raise RuntimeError("the saved model's feature list differs from alerts.features.FEATURES")
    booster = lgb.Booster(model_file=str(C.MODELS / "forecast_v1.txt"))
    cal = joblib.load(C.MODELS / "forecast_v1_calibrator.joblib")
    return meta, booster, cal


def forecast(db, static: dict, sensors: list[int], t_now: int, weather_frames: dict | None = None) -> dict:
    """Wide arrays for the last FETCH_HOURS hours, NowCast, freshness and calibrated
    probabilities at hour t_now for every fresh sensor the ZIP index uses (core_sensors). The
    other sensors are fetched only as those sensors' neighbors: their own neighbors are not all
    fetched, so their features would not match training, and they get no probability.

    If the model cannot be loaded or used (a missing or unreadable file, a feature list that does
    not match), the hour goes on without probabilities: forecast alerts are off, and the alerts
    from current readings still run. The log says why, by the error's type, and "model_error"
    holds that type (None when the model was used), so main() can make the run fail."""
    act = static["active"]
    times = pd.date_range(pd.Timestamp(t_now - (FETCH_HOURS - 1) * 3600, unit="s", tz="UTC"), periods=FETCH_HOURS,
                          freq="h")
    t_s = times.asi8 // 10**9
    pos = {int(t): i for i, t in enumerate(t_s)}
    col = {s: j for j, s in enumerate(sensors)}
    shape = (FETCH_HOURS, len(sensors))
    a, b, hum = np.full(shape, np.nan), np.full(shape, np.nan), np.full(shape, np.nan)
    for r in db.sensor_hourly_since(int(t_s[0])):
        i, j = pos.get(int(r["time_utc"])), col.get(int(r["sensor_index"]))
        if i is None or j is None:
            continue
        a[i, j], b[i, j], hum[i, j] = (np.nan if r[k] is None else float(r[k])
                                       for k in ("pm25_cf_1_a", "pm25_cf_1_b", "humidity"))
    lat = np.array([act[s]["lat"] for s in sensors])
    lon = np.array([act[s]["lon"] for s in sensors])
    cells = [W.cell_key(W.cell_of(la, lo)) for la, lo in zip(lat, lon)]
    if weather_frames is None:
        cell_ix = sorted({tuple(int(v) for v in c.split("_")) for c in cells})
        try:
            df = W.current_for_cells(cell_ix, past_hours=FETCH_HOURS + 2)
            weather_frames = {k: g.drop(columns="cell") for k, g in df.groupby("cell")}
        except Exception as e:                       # weather is optional for the model (LightGBM handles NaN)
            log(f"weather fetch failed ({type(e).__name__}); weather features are missing this hour")
            weather_frames = {}
    wx = F.weather_wide(times, weather_frames, cells)
    cc = F.clean_and_correct(a, b, hum, wx["w_rh"])
    pm = cc["pm"]
    nc = F.nowcast_wide(pm)
    fresh = F.fresh(pm)
    core = set(core_sensors(static))
    rows = np.zeros(shape, bool)
    rows[-1] = fresh[-1] & np.array([s in core for s in sensors], dtype=bool)
    feats = F.build(times, np.array(sensors), lat, lon, pm, cc["rh_sensor"], wx, rows, nowcast=nc)
    prob, threshold, version, model_error = {}, math.inf, None, None
    try:
        meta, booster, cal = load_model()
        if len(feats):
            p = cal.predict(booster.predict(feats[list(F.FEATURES)]))
            prob = {int(s): float(v) for s, v in zip(feats["sensor_index"], p)}
        threshold, version = float(meta["threshold"]), meta["model"]
    except FileNotFoundError as e:
        # No model file (none trained yet, or one deleted): the sensor-first rule still works,
        # forecast alerts are off (threshold infinity), and the log says so every hour.
        prob, model_error = {}, type(e).__name__
        log("WARNING: no trained model in alerts/models; forecast alerts are off this hour, "
            "alerts from current readings still run")
    except Exception as e:                       # a model file that cannot be read or used
        prob, model_error = {}, type(e).__name__
        log(f"WARNING: the model could not be used ({model_error}); forecast alerts are off this "
            "hour, alerts from current readings still run")
    out = {"times": times, "sensors": sensors, "col": col, "pm": pm, "nowcast": nc, "fresh": fresh,
           "prob": prob, "threshold": threshold, "model_version": version, "model_error": model_error}
    db.upsert_forecasts([{"time_utc": int(t_now), "sensor_index": int(s),
                          "nowcast": None if not np.isfinite(nc[-1, col[s]]) else float(nc[-1, col[s]]),
                          "pm25": None if not np.isfinite(pm[-1, col[s]]) else float(pm[-1, col[s]]),
                          "prob": prob.get(int(s)), "model_version": version}
                         for s in sensors if fresh[-1, col[s]] and s in core])
    return out


# ── Decisions per ZIP ────────────────────────────────────────────────────────
def zip_state(z: dict, fc: dict) -> dict:
    col, nc, fresh = fc["col"], fc["nowcast"], fc["fresh"]
    ids = [s for s in zip_sensors(z) if s in col]
    fr = [s for s in ids if fresh[-1, col[s]]]
    def ncv(s, k=-1):
        v = nc[k, col[s]]
        return float(v) if np.isfinite(v) else None
    sensors = [{"sensor_index": s, "nowcast": ncv(s), "prob": fc["prob"].get(s), "fresh": s in fr,
                "last_hour_utc": _last_valid(fc, s)} for s in ids]
    ncs = [ncv(s) for s in fr if ncv(s) is not None]
    prev = [ncv(s, -2) for s in fr if ncv(s, -2) is not None]
    probs = [fc["prob"][s] for s in fr if s in fc["prob"]]
    return {"fresh": fr, "sensors": sensors,
            "nowcast_max": max(ncs) if ncs else None, "nowcast_prev_max": max(prev) if prev else None,
            "prob_max": max(probs) if probs else None,
            "recent_max": [_max_at(fc, fr, k) for k in range(-4, 0)]}


def _last_valid(fc, s):
    v = np.flatnonzero(np.isfinite(fc["pm"][:, fc["col"][s]]))
    return fc["times"][v[-1]].strftime("%Y-%m-%dT%H:%M:%SZ") if v.size else None


def _max_at(fc, sensors, k):
    v = [fc["nowcast"][k, fc["col"][s]] for s in sensors]
    v = [x for x in v if np.isfinite(x)]
    return float(max(v)) if v else None


def decide(st: dict, threshold: float) -> dict | None:
    """The alert that fires this hour (before cooldown), or None."""
    nc, p = st["nowcast_max"], st["prob_max"]
    if not st["fresh"]:
        return None
    lvl = level_for_nowcast(nc)
    if lvl in ("red", "purple"):
        return {"level": lvl, "kind": "sensor_first"}
    if lvl == "orange":
        return {"level": "orange", "kind": "sensor_first"}
    if p is not None and p >= threshold:
        return {"level": "orange", "kind": "forecast"}
    return None


def severity(level: str, kind: str, nowcast: float | None) -> int:
    """How bad an alert says the air is: 0 a chance of orange (a forecast), 1 orange now, 2 red,
    3 purple, and 4 Hazardous (a purple alert whose NowCast is 225.5 or more: the email has its own
    words for it)."""
    if kind == "forecast":
        return 0
    if level == "purple" and nowcast is not None and category(nowcast)["key"] == "hazardous":
        return 4
    return SEVERITY[level]


def pause(db, zip_code: str, d: dict, mine: int, t_now: int) -> tuple[bool, list[dict]]:
    """(held, open): whether the 6-hour pause holds back the alert `d` (from decide), whose severity
    is `mine`, and the ZIP's alerts of the last COOLDOWN_H hours that are still open, oldest first.

    An alert is held back while one that said the air is at least as bad is less than COOLDOWN_H
    hours old. So air that has got worse is never held back, and neither is orange air after an email
    that only gave a chance of it. Nor is bad air that a sensor shows after the note that the alert is
    over, which closes the alerts before it: the last thing their readers were told is that they can
    be active outside. (A forecast still waits for them.)"""
    rows = db.alerts_since(zip_code, t_now - (C.COOLDOWN_H - 1) * 3600)
    after_note = 1 + max((i for i, r in enumerate(rows) if r["level"] == "improving"), default=-1)
    still_open = rows[after_note:]
    counted = still_open if d["kind"] == "sensor_first" else [r for r in rows if r["level"] in SEVERITY]
    return any(severity(r["level"], r["kind"], (r["trigger"] or {}).get("nowcast_max")) >= mine
               for r in counted), still_open


def counts_as_told() -> tuple[str, ...]:
    """The send statuses after which a reader has been told. While email is off (dry run) or goes only
    to the test inbox, printed and held-back emails count too, so the hours pass as they would with
    email on. Once it is on, only an email that went out counts: whoever's was printed or held back
    gets the air now."""
    if C.dry_run():
        return ("sent", "dry_run", "blocked_not_test_inbox")
    return ("sent",) if C.send_to_subscribers() else ("sent", "blocked_not_test_inbox")


def open_alert(db, zip_code: str) -> dict | None:
    """The ZIP's last alert, or None if it has had none or a note said since then that it is over."""
    last = db.last_alert(zip_code, (*SEVERITY, "improving"))
    return last if last and last["level"] != "improving" else None


def _later(a: dict, b: dict) -> bool:
    """Whether alert row a came after row b: a rerun can add both in the same hour."""
    return (a["hour_utc"], a["id"]) > (b["hour_utc"], b["id"])


def urgency(z: dict, fc: dict) -> int:
    """The place of a ZIP in the hour's order (lowest first): the worst air first, then forecasts, then
    everything else. Resend's free plan takes 100 emails a day, so if they run out, it is the notes
    and the forecasts that wait. Never raises: a ZIP that cannot be judged goes last and fails in
    its own turn."""
    try:
        st = zip_state(z, fc)
        d = decide(st, fc["threshold"])
        return -1 - severity(d["level"], d["kind"], st["nowcast_max"]) if d else 0
    except Exception:
        return 0


def improving_due(db, zip_code: str, st: dict, t_now: int) -> dict | None:
    """The episode to close with an improving note, if every fresh sensor has
    stayed below 35.5 for the last 2 hours (both after the last alert). The episode
    is every alert since the ZIP's last improving note (all of its alerts if it has
    had none), however long ago it began; the note goes out at its highest level."""
    last = open_alert(db, zip_code)
    if last is None:
        return None
    if t_now - C.IMPROVING_H * 3600 < int(last["hour_utc"]):
        return None
    if st["nowcast_max"] is None or st["nowcast_prev_max"] is None:
        return None
    if st["nowcast_max"] >= C.LEVEL1 or st["nowcast_prev_max"] >= C.LEVEL1:
        return None
    # The episode: every alert after the ZIP's last improving note, with no time limit, so a
    # purple alert days before the last orange one still sets the level.
    note = db.last_alert(zip_code, ("improving",))
    alerts = [r for r in db.alerts_since(zip_code, int(note["hour_utc"]) if note else 0)
              if r["level"] in SEVERITY and (note is None or _later(r, note))]
    levels = {r["level"] for r in alerts}
    top = "purple" if "purple" in levels else ("red" if "red" in levels else "orange")
    # Readings are stamped at the end of their hour (as in active_alert and last_update_utc):
    # the first of the two clean hours, t_now - 1h, was reported at t_now.
    return {"level": top, "since_utc": t_now, "first_hour_utc": int(alerts[0]["hour_utc"]),
            "first_id": int(alerts[0]["id"]), "sensor_first": any(r["kind"] == "sensor_first" for r in alerts)}


def note_to_send(db, zip_code: str, t_now: int) -> dict | None:
    """The note that the ZIP's alert is over, if it is from this hour, or from the last NOTE_TRIES_H
    hours and no alert came after it: then some of its emails may have failed."""
    last = db.last_alert(zip_code, (*SEVERITY, "improving"))
    if last is None or last["level"] != "improving" or int(last["hour_utc"]) < t_now - NOTE_TRIES_H * 3600:
        return None
    return last if (last["trigger"] or {}).get("first_id") else None      # not a note of the version before


def reached_orange(z: dict, fc: dict, imp: dict, t_now: int) -> bool | None:
    """Whether the air really was orange during the episode that improving_due wants to close: a
    sensor-first alert says so, and so does a NowCast of 35.5 or more in any hour after the first
    alert (one that no run saw at the time records no alert). False when every sensor that was
    current at the first alert has a NowCast below that in each of those hours; None when it cannot
    be told, because one is missing (the sensor that caused the alert may be the one that stopped)
    or the episode is older than the run's FETCH_HOURS."""
    if imp["sensor_first"]:
        return True
    t_s, first = [int(t.timestamp()) for t in fc["times"]], imp["first_hour_utc"]
    cols = [fc["col"][s] for s in zip_sensors(z) if s in fc["col"]]
    nowcast = fc["nowcast"][np.ix_([i for i, t in enumerate(t_s) if first < t <= t_now], cols)]
    if (nowcast[np.isfinite(nowcast)] >= C.LEVEL1).any():
        return True
    if first not in t_s:
        return None
    current = fc["fresh"][t_s.index(first), cols]
    return False if current.any() and np.isfinite(nowcast[:, current]).all() else None


# ── Sending ──────────────────────────────────────────────────────────────────
def recipients(subs: list[dict], zip_code: str, level: str) -> list[dict]:
    """The confirmed subscribers who get this ZIP's alert or improving note at this level: those
    who chose "sensitive" for orange, everyone for red and purple. Each comes back with its label
    for this ZIP as "zip_label" (None unless it is text).

    A subscription that cannot be read (its zips are not a list of {"zip": ...}, or its level or
    language is missing or unknown) is skipped with one log line that names only the ZIP code (no
    id, address or token), and every other subscriber still comes back. One whose zips can be read
    but do not include this ZIP is passed over without a log line."""
    out = []
    for s in subs:
        if isinstance(s, dict) and not s.get("confirmed"):
            continue
        zips = s.get("zips") if isinstance(s, dict) else None
        if _readable_zips(zips):
            mine = [e for e in zips if e["zip"] == zip_code]
            if not mine:
                continue                             # a subscriber of other ZIP codes
            readable = s.get("level") in C.LEVEL_CHOICES and s.get("language") in C.LANGUAGE_CHOICES
        else:
            mine, readable = [], False
        if not readable:
            log(f"{zip_code}: skipped a subscription that could not be read")
            continue
        if level == "orange" and s["level"] != "sensitive":
            continue
        label = mine[0].get("label")
        out.append({**s, "zip_label": label if isinstance(label, str) else None})
    return out


def _readable_zips(zips) -> bool:
    """True for a list of {"zip": "<text>", ...} entries, the form the sign-up stores."""
    return isinstance(zips, list) and all(isinstance(e, dict) and isinstance(e.get("zip"), str) for e in zips)


TEST_SUBJECT_PREFIX = {"en": "[Test]", "es": "[Prueba]"}


@dataclass
class SendGuard:
    """Shared by every email of one hourly run (see run()). Once the hour's sends (emailer.send
    calls) have taken budget_s seconds in all, or the clock (_send_clock) has reached `deadline`
    (the run's own time limit, RUN_BUDGET_S after it started; None for none), the later emails are
    not handed to Resend: each gets status "error", so it is counted as failed and recorded as such
    in `sends`, and `skipped` counts them. `stopped` says which limit stopped them: "time_budget"
    or "run_time_limit" (the budget when both were reached, as it is checked first). The send in
    progress still finishes, so the hour's sends take at most the budget plus one send (Resend's
    15-second timeout, or about a minute when it keeps answering "try again later"). A slow or
    hanging Resend thus cannot hold the job past its 20-minute limit, after which GitHub would
    cancel it before the later ZIP codes and the housekeeping. A dry run prints its emails, which
    takes no time worth counting."""
    budget_s: float = SEND_BUDGET_S
    spent_s: float = 0.0
    skipped: int = 0
    deadline: float | None = None
    stopped: str | None = None

    def out_of_time(self) -> bool:
        """True once no more emails may be sent this hour (`stopped` then says why)."""
        if self.stopped is None:
            if self.spent_s >= self.budget_s:
                self.stopped = "time_budget"
            elif self.deadline is not None and _send_clock() >= self.deadline:
                self.stopped = "run_time_limit"
        return self.stopped is not None


_send_clock = time.monotonic   # times the sends a SendGuard counts and its deadline; tests replace it


def send_alert(db, alert_id: int | None, zip_code: str, z: dict, level: str, kind: str, st: dict,
               subs: list[dict], since_utc: int | None = None, test_to: str | None = None,
               counts: dict | None = None, guard=None, send_guard: SendGuard | None = None, *,
               as_of_utc: int, reached: bool | None = True, refused: dict | None = None) -> dict:
    """Write the message once (both languages) and email each recipient.

    `as_of_utc` is the end of the run's hour, the time of its NowCasts. The email gives it as a clock
    time, and for a forecast the end of the forecast window (config.HORIZON_H hours later): someone
    who opens the email hours later could not tell which "next 3 hours" it means.

    `reached` is for an improving note: whether the air really was orange since the alert
    (reached_orange). The model only knows "the air has gone back below orange", which is untrue
    when a forecast did not come true. So for False, and for None (some readings are missing), a
    fixed sentence is used and no call is made; the same for Hazardous air, a level the model is
    not told about.

    `guard` is the run's messages.CallGuard (see run()), shared by every message of the hour, so
    that once a call to Claude fails, or the hour's calls have used up their time, the hour's other
    messages use the fixed templates without calling. None (the --force-test-alert demo) makes one
    call with the SDK's default retries. `send_guard` is the run's SendGuard, shared by every email
    of the hour: once the hour's sends have taken its budget, or the run has reached its time
    limit, the later emails are not sent (status "error"). None (the demo) sends without a limit.

    A failure to prepare, send or record one email does not stop the others, and neither does a
    failure to write the message's log row in `alert_messages`. An email that could not be prepared
    or sent gets status "error" (and a log line with the exception's name if it raised); that alone
    does not make the ZIP fail. The first error in writing either record (the log row, or a send in
    `sends`) is raised after every recipient was handled, so the ZIP is reported as failed and the
    run exits with code 1.

    Each email's status is also added to `counts` (the hour's totals, when given) as soon as it is
    known, so the totals include the emails of a ZIP that is reported as failed afterwards. Why an
    email did not go out is counted in `refused` in the same way, as a short code ("resend 429
    daily_quota_exceeded"), never with an address or Resend's own message.

    With `test_to` (the --force-test-alert demo), the one recipient is that address: if it has a
    confirmed subscription, its language, its label for this ZIP and its real unsubscribe link and
    List-Unsubscribe headers are used, so the test plan can unsubscribe from the alert; if not, the
    sample is in both languages with no label, its Unsubscribe link goes to the Alerts tab, and it has
    no List-Unsubscribe headers. An unconfirmed sign-up for the address is passed over: anyone who
    knows the address can make one, with any choices, and in GitHub Actions the sample is printed in
    the public log (dry run), where those choices would show that the address was not confirmed
    yet. Test sends are not recorded in `sends`."""
    from . import crypto, email_render, emailer, messages, templates
    first_error: list[Exception] = []                # raised once every recipient was handled

    def record_message(row: dict) -> None:
        """db.log_message for messages.generate, except that an error is kept for later instead of
        raised, so the emails still go out."""
        try:
            db.log_message(row)
        except Exception as e:
            if not first_error:
                first_error.append(e)

    status = _status_for_email(st)
    distance = z["nearest"]["km"] if z["distance_note"] else None
    fixed = None
    if kind == "improving" and reached is not True:
        fixed = templates.not_reached(reached)
    elif kind == "sensor_first" and status["category"] == "hazardous":
        fixed = "hazardous"
    if fixed:
        text = templates.FIXED[fixed]
        msg = {"en": templates.fill(text["en"], {"place": z["label"]}, "en"),
               "es": templates.fill(text["es"], {"place": z["label_es"]}, "es"), "used": "fixed", "reasons": [fixed]}
        if distance is not None:
            msg.update({lang: templates.closest_sensor(msg[lang], lang) for lang in templates.LANGS})
        record_message({"alert_id": alert_id, "zip": zip_code, "level": level, "kind": kind, **msg})
    else:
        trend = messages.trend_phrase(kind, level, st.get("recent_max") or [], st.get("prob_max"))
        values = messages.values_for(kind, st.get("prob_max"), _local_time(since_utc) if since_utc else None)
        msg = messages.generate(z["label"], z["label_es"], level, kind, trend, values, log=record_message,
                                zip_code=zip_code, alert_id=alert_id, guard=guard, far=distance is not None)
    sent = dict.fromkeys(EMAIL_STATUSES, 0)
    if test_to:
        try:
            sub = db.get_subscription_by_hash(crypto.email_hash(test_to))
        except crypto.NotConfigured:                 # no pepper: no lookup, a generic sample
            sub = None
        if sub and not sub.get("confirmed"):
            sub = None                               # anyone can sign up an address: see the docstring
        label = None
        if sub:
            label = next((zl.get("label") for zl in sub.get("zips") or [] if zl.get("zip") == zip_code), None)
        targets = [{"id": None, "email": test_to, "language": sub["language"] if sub else "both",
                    "zip_label": label, "unsubscribe_token": sub["unsubscribe_token"] if sub else None}]
    else:
        targets = subs
    said = None if kind == "improving" else severity(level, kind, st.get("nowcast_max"))
    for t in targets:
        if not test_to and _unsubscribed(db, t["id"]):
            continue                                 # the page has told them that no more emails come
        try:
            email = t["email"] if test_to else crypto.decrypt_email(t["email_enc"])
            token = t.get("unsubscribe_token")
            # The visible link and the List-Unsubscribe headers have the same address (no headers for a
            # test email with no subscription behind it: there is nothing to unsubscribe).
            one_click = email_render.one_click_url_for(token) if token else None
            unsub = one_click or email_render.alerts_tab_url(zip_code)
            subject, html, text, headers = email_render.alert_email(
                t["language"], kind, level, {"en": msg["en"], "es": msg["es"]},
                {"en": z["label"], "es": z["label_es"]}, t.get("zip_label"), zip_code, distance, status, unsub,
                one_click, as_of=_local_time(as_of_utc), until=_local_time(as_of_utc + C.HORIZON_H * 3600),
                chance=st.get("prob_max"), ai=msg["used"] == "ai")
            if test_to:
                prefix = " / ".join(TEST_SUBJECT_PREFIX[lang] for lang in email_render.languages(t["language"]))
                subject = f"{prefix} {subject}"
            if send_guard is not None and send_guard.out_of_time():
                send_guard.skipped += 1                  # the hour's sends are out of time: not sent
                res = {"status": "error", "id": None, "error": "out of time"}
            else:
                started = _send_clock()
                try:
                    res = emailer.send(email, subject, html, text, headers)
                finally:
                    if send_guard is not None:
                        send_guard.spent_s += _send_clock() - started
        except Exception as e:                       # one bad row must not stop the other emails
            log(f"{zip_code}: could not prepare or send one email ({type(e).__name__})")
            res = {"status": "error", "id": None, "error": type(e).__name__}
        sent[res["status"]] = sent.get(res["status"], 0) + 1
        if counts is not None:
            counts[res["status"]] = counts.get(res["status"], 0) + 1
        if res["status"] == "error" and refused is not None:
            why = emailer.error_code(res.get("error"))
            refused[why] = refused.get(why, 0) + 1
        if not test_to and alert_id is not None:
            try:
                db.record_send(alert_id, t["id"], t["language"], res["status"], res.get("id"), said)
            except Exception as e:                   # one unrecorded send must not stop the other emails
                if not first_error:
                    first_error.append(e)
    if first_error:
        raise first_error[0]
    return {"message_used": msg["used"], "reasons": msg["reasons"], **sent}


def _unsubscribed(db, sub_id: int) -> bool:
    """Whether a subscriber has unsubscribed since the run read the list: a run can send for minutes.
    If the database does not say, no: the email goes out."""
    try:
        return not db.subscription_exists(sub_id)
    except Exception:
        return False


def _tz():
    from zoneinfo import ZoneInfo
    return ZoneInfo(C.LOCAL_TZ)


def _local_time(utc: int) -> datetime:
    """A UNIX time as the clock in Dallas shows it (no time zone attached)."""
    return datetime.fromtimestamp(utc, timezone.utc).astimezone(_tz()).replace(tzinfo=None)


def _status_for_email(st: dict) -> dict:
    nc = st.get("nowcast_max")
    cat = category(nc) if nc is not None else None
    return {"nowcast": nc, "aqi": aqi_index(nc) if nc is not None else None,
            "category": cat["key"] if cat else None, "category_name": cat["name"] if cat else None,
            "color": cat["color"] if cat else None, "prob_orange_3h": st.get("prob_max")}


def status_payload(zip_code: str, z: dict, st: dict | None, active: dict | None, t_now: int, now_iso: str) -> dict:
    base = {"zip": zip_code, "label": z["label"], "label_es": z["label_es"], "uses_nearest": z["uses_nearest"],
            "nearest_km": z["nearest"]["km"], "distance_note": z["distance_note"], "updated_at": now_iso,
            "last_update_utc": iso(t_now + 3600)}
    if not st or not st["fresh"]:
        return {**base, "status": "no_data", "nowcast": None, "aqi": None, "category": None, "category_name": None,
                "color": None, "prob_orange_3h": None, "sensors": (st or {}).get("sensors", []), "active_alert": None}
    s = _status_for_email(st)
    return {**base, "status": "ok", **s, "sensors": st["sensors"], "active_alert": active}


def active_alert(db, zip_code: str, t_now: int) -> dict | None:
    last = open_alert(db, zip_code)
    if not last or t_now - int(last["hour_utc"]) >= C.COOLDOWN_H * 3600:
        return None
    return {"level": last["level"], "kind": last["kind"], "since_utc": iso(int(last["hour_utc"]) + 3600)}


# ── One ZIP's hour ───────────────────────────────────────────────────────────
def handle_zip(db, zip_code: str, z: dict, fc: dict, subs: list[dict], t_now: int, now_iso: str,
               summary: dict, guard=None, send_guard: SendGuard | None = None) -> None:
    """Decide, record and send this hour's alert or improving note for one ZIP, then write its
    status. Adds what it did to `summary`, and its emails to the hour's totals in summary["emails"].
    `guard` (the run's messages.CallGuard) and `send_guard` (its SendGuard) are passed on to
    send_alert."""
    emails = summary.setdefault("emails", dict.fromkeys(EMAIL_STATUSES, 0))
    refused = summary.setdefault("emails_refused", {})
    st = zip_state(z, fc)
    if not st["fresh"]:
        db.upsert_alert_status(zip_code, status_payload(zip_code, z, st, None, t_now, now_iso), now_iso)
        summary["no_data"] += 1                       # counted once written, so a failed ZIP is only in errors
        return
    d = decide(st, fc["threshold"])
    if d:
        mine = severity(d["level"], d["kind"], st["nowcast_max"])
        rc = recipients(subs, zip_code, d["level"])
        held, still_open = pause(db, zip_code, d, mine, t_now)
        if not held:
            trig = {"nowcast_max": st["nowcast_max"], "prob_max": st["prob_max"],
                    "threshold": fc["threshold"], "fresh_sensors": st["fresh"]}
            alert_id = db.insert_alert(zip_code, d["level"], t_now, d["kind"], trig)
            if alert_id is not None:
                summary["alerts"].append({"zip": zip_code, **d})
                still_open.append({"id": alert_id})
        if rc and still_open:
            # A new alert goes to everyone. During the pause (and in a second run of the same hour) the
            # air now goes to those whose emails so far said less, or did not go out, or who
            # confirmed their sign-up since.
            told = db.told(zip_code, still_open[0]["id"], mine, counts_as_told())
            rc = [s for s in rc if s["id"] not in told]
            if rc:
                r = send_alert(db, still_open[-1]["id"], zip_code, z, d["level"], d["kind"], st, rc, counts=emails,
                               guard=guard, send_guard=send_guard, as_of_utc=t_now + 3600, refused=refused)
                summary["sends"][zip_code] = r
    else:
        imp = improving_due(db, zip_code, st, t_now)
        if imp:
            trig = {"nowcast_max": st["nowcast_max"], "episode_level": imp["level"], "first_id": imp["first_id"],
                    "reached_orange": reached_orange(z, fc, imp, t_now)}
            if db.insert_alert(zip_code, "improving", t_now, "improving", trig) is not None:
                summary["improving"].append(zip_code)
        note = note_to_send(db, zip_code, t_now) if subs and st["nowcast_max"] is not None else None
        if note:
            # Only for those who were sent an alert: to anyone else, "the air alert is over" is news.
            # And only until it has reached them: this hour, or the next ones if their email failed.
            told = db.told(zip_code, note["trigger"]["first_id"], 0, counts_as_told())
            told -= db.sent_to(note["id"], counts_as_told())
            rc = [s for s in recipients(subs, zip_code, note["trigger"]["episode_level"]) if s["id"] in told]
            if rc:
                r = send_alert(db, note["id"], zip_code, z, note["trigger"]["episode_level"], "improving", st, rc,
                               since_utc=int(note["hour_utc"]), counts=emails, guard=guard, send_guard=send_guard,
                               as_of_utc=t_now + 3600, reached=note["trigger"]["reached_orange"], refused=refused)
                summary["sends"][zip_code] = r
    db.upsert_alert_status(zip_code, status_payload(zip_code, z, st, active_alert(db, zip_code, t_now),
                                                    t_now, now_iso), now_iso)


def status_after_failure(db, zip_code: str, z: dict, fc: dict, t_now: int, now_iso: str) -> str | None:
    """After a ZIP's hour failed, still write its status if that can be done safely: its current
    readings and any active alert when both can be read, else "No current data" (which points to
    AirNow). Returns the status written ("ok" or "no_data"), or None if none could be written.
    Never raises."""
    payloads = []
    try:
        st = zip_state(z, fc)
        active = active_alert(db, zip_code, t_now) if st["fresh"] else None
        payloads.append(status_payload(zip_code, z, st, active, t_now, now_iso))
    except Exception:
        pass
    try:
        payloads.append(status_payload(zip_code, z, None, None, t_now, now_iso))
    except Exception:
        pass
    for payload in payloads:
        try:
            db.upsert_alert_status(zip_code, payload, now_iso)
        except Exception:
            continue
        return payload["status"]
    return None


def where_raised(exc: BaseException) -> str:
    """Where an exception came from in our code, for the log: the frames in the alerts modules
    below the one that caught it, outermost first, as "run_hourly.py:412 in handle_zip >
    messages.py:690 in generate" (the innermost frame if none is ours). File names, line numbers
    and function names only: never the exception's message, which could quote an email address,
    a token or a connection string. Used for a failed ZIP's log line, and by main() for an error
    that stopped the run in GitHub Actions. Never raises."""
    try:
        frames = traceback.extract_tb(exc.__traceback__)
        ours = [f for f in frames[1:] if Path(f.filename).resolve().parent == C.ROOT] or frames[-1:]
        return " > ".join(f"{Path(f.filename).name}:{f.lineno} in {f.name}" for f in ours) or "an unknown place"
    except Exception:                                # the log line must never stop the run
        return "an unknown place"


# ── Housekeeping ─────────────────────────────────────────────────────────────
# How the done line reports each housekeeping step's count (prune_signup_attempts counts the
# records it deleted plus the records whose IP hash it blanked).
PRUNED_TEXT = {
    "sensor_hourly": "{} readings deleted",
    "forecasts": "{} forecasts deleted",
    "signup_attempts": "{} sign-up records (IP hash blanked or record deleted)",
    "unconfirmed_subscriptions": "{} unconfirmed sign-ups deleted",
}
# In GitHub Actions, whose logs are public, these steps are named without their count when they ran.
# The unconfirmed sign-ups deleted would show whether an address someone signed up 7 days earlier was
# new or unconfirmed (1) or already confirmed (0). Every other count is the same for any address:
# each sign-up within the limits makes one sign-up record (none while sign-up is closed to everyone),
# whatever the address.
PRUNED_TEXT_PUBLIC = {
    "unconfirmed_subscriptions": "unconfirmed sign-ups deleted (count not shown in public logs)",
}


def housekeeping(db, clock: int) -> tuple[dict, list[dict]]:
    """Delete or blank old rows, each step on its own. Readings older than SENSOR_HOURLY_KEEP_DAYS
    and forecasts older than FORECAST_KEEP_DAYS are deleted; sign-up records lose their IP hash
    after an hour and are deleted after a day; sign-ups still unconfirmed UNCONFIRMED_KEEP_DAYS
    after their last confirmation email are deleted. `clock` is the run's time in UNIX seconds.

    Returns (pruned, errors). pruned maps each step ("sensor_hourly", "forecasts",
    "signup_attempts", "unconfirmed_subscriptions") to the rows it deleted or changed, or None if
    it failed. errors has one {"table": <that key>, "error": <exception name>} per failed step. A
    failed step is logged as "housekeeping: <table> failed (<exception name>)", never with the
    exception's message, and the other steps still run."""
    at = datetime.fromtimestamp(clock, timezone.utc)
    steps = {
        "sensor_hourly": lambda: db.prune_sensor_hourly(C.SENSOR_HOURLY_KEEP_DAYS, now=clock),
        "forecasts": lambda: db.prune_forecasts(FORECAST_KEEP_DAYS, now=clock),
        "signup_attempts": lambda: db.prune_signup_attempts(now=clock),
        "unconfirmed_subscriptions": lambda: db.prune_unconfirmed(C.UNCONFIRMED_KEEP_DAYS, now=at),
    }
    pruned, errors = {}, []
    for table, step in steps.items():
        try:
            pruned[table] = step()
        except Exception as e:                       # one step's failure must not stop the others
            name = type(e).__name__
            pruned[table] = None
            errors.append({"table": table, "error": name})
            log(f"housekeeping: {table} failed ({name})")
    return pruned, errors


def pruned_text(pruned: dict) -> str:
    """'3 readings deleted, forecasts failed, ...': each housekeeping step's count, or that it failed.
    In GitHub Actions a step of PRUNED_TEXT_PUBLIC that ran is named without its count."""
    public = in_github_actions()
    parts = []
    for k, n in pruned.items():
        if n is None:
            parts.append(f"{k} failed")
        elif public and k in PRUNED_TEXT_PUBLIC:
            parts.append(PRUNED_TEXT_PUBLIC[k])
        else:
            parts.append(PRUNED_TEXT.get(k, k + ": {}").format(n))
    return ", ".join(parts)


def done_line(summary: dict) -> str:
    """The run's last log line. Counts only: no ZIP code, address, token or subscription id.

    In GitHub Actions, whose logs are public, the step that deletes unconfirmed sign-ups is named
    without its count, as "unconfirmed sign-ups deleted (count not shown in public logs)", or
    "unconfirmed_subscriptions failed" if it failed. Someone could sign up another
    person's address just after an hourly run; 7 days later the count would be 1 if that address
    was new or unconfirmed and 0 if it was already confirmed. summary["pruned"] keeps the number,
    and anywhere else (private logs) the line shows it."""
    e = summary["emails"]
    return (f"done: {len(summary['alerts'])} alerts, {len(summary['improving'])} improving notes, "
            f"{summary['no_data']} ZIPs without current data, {len(summary['errors'])} ZIPs with errors; "
            f"emails: {e['dry_run']} dry run, {e['sent']} sent, {e['blocked_not_test_inbox']} blocked "
            f"(not the test inbox), {e['error']} failed; old rows: {pruned_text(summary['pruned'])}")


def refused_text(refused: dict | None) -> str:
    """'resend 429 daily_quota_exceeded: 18, network error ReadTimeout: 2': why emails did not go out."""
    return ", ".join(f"{why}: {n}" for why, n in sorted((refused or {}).items())) or "reason unknown"


# ── The run ──────────────────────────────────────────────────────────────────
def run(now: datetime | None = None, skip_fetch: bool = False, weather_frames: dict | None = None) -> dict:
    """One hourly run, for the latest complete hour (see SETTLE_S) before `now` (default: the current time).

    Returns its summary:
      hour_utc, alerts, improving and no_data;
      sends: per ZIP whose send_alert finished, what it returned (the message used and the email
        counts by status). A ZIP whose send_alert raised is not in it; one that failed later (its
        status could not be written) is in it and in errors too;
      emails: the hour's email totals across all ZIPs by status ("dry_run", "sent",
        "blocked_not_test_inbox", "error"), including the emails of a ZIP reported as failed;
      emails_refused: why the emails with status "error" did not go out: a short code
        (emailer.error_code) and how many emails it stopped;
      errors: one {"zip", "error"} per ZIP whose handling failed, with the exception's name;
      fetch_error: why the PurpleAir fetch counts as failed (see fetch_problem), or None;
      model_error: the name of the error that kept the model from being used this hour (forecast
        alerts were off), or None;
      no_current_data: True when no sensor the ZIP codes use was current, so every ZIP code got
        "No current data";
      pruned: the rows each housekeeping step deleted or changed, None for a step that failed;
      housekeeping_errors: one {"table", "error"} per failed housekeeping step ("table" is its key
        in pruned, "error" the exception's name).

    The ZIP codes are handled in the order of `urgency`, the worst air first.

    A failure while handling one ZIP is logged and listed in errors, and the other ZIPs are still
    handled. A failed housekeeping step is logged and listed in housekeeping_errors, and the other
    steps still run. A failure before the ZIP loop raises (main() decides how it is logged); once
    the database is open and its tables are made (db.init), the housekeeping still runs first, so
    old IP hashes are blanked even while the forecast is broken.

    Every message of the hour shares one messages.CallGuard: one client without retries, and once a
    call to Claude fails, or the hour's calls have taken the guard's budget (messages.GUARD_BUDGET_S,
    5 minutes) in all, the hour's later messages use the fixed templates without calling (one log
    line says which, with a failed call's error type only), so a failing or slow API cannot hold the
    job past its time limit. Every email of the hour shares one SendGuard in the same way: once the
    hour's sends have taken SEND_BUDGET_S (5 minutes) in all, its later emails are not sent, and one
    log line says how many. Both guards also stop RUN_BUDGET_S (11 minutes) after the run started,
    so slow services cannot add up past the job's limit either."""
    from . import db as dbm
    from . import messages
    run_started = _send_clock()
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    clock = int(now.timestamp())
    t_now = (clock - SETTLE_S) // 3600 * 3600 - 3600             # the latest complete hour
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    static = load_static()
    db = dbm.connect()
    try:
        db.init()
        try:
            sensors = fetch_set(static)
            core = core_sensors(static)
            log(f"hour {iso(t_now)}: {len(sensors)} sensors to read")
            fetch_error = None
            if not skip_fetch:
                fs = fetch_new_hours(db, sensors, t_now, core=set(core))
                log(f"PurpleAir: {fs['calls']} calls, {fs['rows']} rows stored, {fs['failed']} failed")
                fetch_error = fetch_problem(fs)
            fc = forecast(db, static, sensors, t_now, weather_frames)
            log(f"forecast: {int(fc['fresh'][-1].sum())} fresh sensors, {len(fc['prob'])} probabilities")
            log_failing_sensors(db, core, t_now)
            # No sensor the ZIP codes use is current: every ZIP code shows "No current data".
            no_current = not any(fc["fresh"][-1, fc["col"][s]] for s in core if s in fc["col"])
            subs = db.confirmed_subscriptions()
            summary = {"hour_utc": iso(t_now), "alerts": [], "improving": [], "no_data": 0, "sends": {},
                       "emails": dict.fromkeys(EMAIL_STATUSES, 0), "emails_refused": {}, "errors": [],
                       "fetch_error": fetch_error,
                       "model_error": fc["model_error"], "no_current_data": no_current}
            # The run's own time limit, on each guard's clock: no call to Claude and no email starts
            # once RUN_BUDGET_S have passed since the run started.
            left = RUN_BUDGET_S - (_send_clock() - run_started)
            guard = messages.CallGuard(deadline=messages._clock() + left)   # every message of this hour
            send_guard = SendGuard(deadline=_send_clock() + left)            # every email of this hour
            for zip_code, z in sorted(static["zip_index"]["zips"].items(), key=lambda item: urgency(item[1], fc)):
                try:
                    handle_zip(db, zip_code, z, fc, subs, t_now, now_iso, summary, guard=guard,
                               send_guard=send_guard)
                except Exception as e:               # one ZIP's failure must not stop the others
                    name = type(e).__name__
                    summary["errors"].append({"zip": zip_code, "error": name})
                    log(f"{zip_code}: failed ({name}) at {where_raised(e)}")
                    if status_after_failure(db, zip_code, z, fc, t_now, now_iso) is None:
                        log(f"{zip_code}: its status could not be written either")
            if guard.tripped == "time_budget":                # set only by a message it then kept from calling
                log(f"messages: this hour's calls to Claude took {guard.budget_s / 60:g} minutes in all, so its "
                    f"later messages used the fixed templates without calling")
            elif guard.tripped == "run_time_limit":           # likewise
                log(f"messages: the run reached its {RUN_BUDGET_S / 60:g}-minute limit, so its later messages "
                    f"used the fixed templates without calling")
            elif guard.tripped:
                log(f"messages: a call to Claude failed ({guard.tripped}), so any later messages this hour "
                    f"used the fixed templates without calling")
            if send_guard.skipped:
                n = send_guard.skipped
                why = (f"this hour's emails took {send_guard.budget_s / 60:g} minutes to send in all"
                       if send_guard.stopped == "time_budget" else
                       f"the run reached its {RUN_BUDGET_S / 60:g}-minute limit")
                log(f"emails: {why}, so the {plural_emails(n)} after that {'was' if n == 1 else 'were'} not "
                    f"sent (counted as failed)")
        except Exception:
            # The hour stopped before its ZIP codes were handled. Old rows are still deleted and old
            # IP hashes blanked, then the error goes on to the caller.
            pruned, _ = housekeeping(db, clock)
            log(f"housekeeping after the failed hour, old rows: {pruned_text(pruned)}")
            raise
        summary["pruned"], summary["housekeeping_errors"] = housekeeping(db, clock)
        log(done_line(summary))
        return summary
    finally:
        db.close()


def force_test_alert(zip_code: str) -> dict:
    """One sample alert for a ZIP, sent only to ALERTS_TEST_INBOX (spec Phase 2)."""
    from . import db as dbm
    if not ZIP_RE.match(zip_code or ""):
        raise SystemExit("--force-test-alert needs a five-digit ZIP code")
    static = load_static()
    z = static["zip_index"]["zips"].get(zip_code)
    if z is None:
        raise SystemExit(f"{zip_code} is not a Dallas County ZIP code in alerts/static/zip_index.json")
    inbox = C.env("ALERTS_TEST_INBOX")
    if not inbox:
        raise SystemExit("ALERTS_TEST_INBOX is not set")
    db = dbm.connect()
    db.init()
    try:
        hour = int(time.time()) // 3600 * 3600              # alert keys are whole UTC hours
        cur = db.alert_status_all().get(zip_code) or {}
        nc = cur.get("nowcast")
        # A sample orange forecast alert. The chance is the fixed SAMPLE_PROB, not a forecast, so
        # the subject says [Test].
        st = {"fresh": [], "nowcast_max": nc, "prob_max": SAMPLE_PROB,
              "recent_max": [nc] if nc is not None else []}
        alert_id = db.insert_alert(zip_code, "test", hour, "forecast", {"forced": True, "sample_prob": SAMPLE_PROB})
        if alert_id is None:
            log(f"a test alert for {zip_code} was already recorded this hour; sending another sample")
        refused: dict = {}
        r = send_alert(db, alert_id, zip_code, z, "orange", "forecast", st, [], test_to=inbox, as_of_utc=hour,
                       refused=refused)
        log(f"test alert for {zip_code}: message {r['message_used']}, "
            + ", ".join(f"{k} {v}" for k, v in r.items() if isinstance(v, int) and v)
            + (f" ({refused_text(refused)})" if refused else ""))
        return r
    finally:
        db.close()


def configured() -> list[str]:
    """The settings an hourly run needs that are unset. Without DATABASE_URL the run would use a
    SQLite file that a GitHub Actions runner throws away, so cooldowns and the once-only rule could
    not work; for a local run, set DATABASE_URL=sqlite:///alerts/data/alerts.db."""
    return [k for k in ("PURPLEAIR_API_KEY", "DATABASE_URL") if not C.env(k)]


def housekeeping_only(now: datetime | None = None) -> dict:
    """The hour's housekeeping alone (see housekeeping), for when DATABASE_URL is set but
    PURPLEAIR_API_KEY is not: there is nothing to read or forecast, but old IP hashes must still be
    blanked on time, and old sign-up records and expired sign-ups deleted. Returns a summary with
    "pruned", "housekeeping_errors" and an empty "errors", as run() does."""
    from . import db as dbm
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    db = dbm.connect()
    try:
        db.init()
        pruned, steps = housekeeping(db, int(now.timestamp()))
        log(f"housekeeping only, old rows: {pruned_text(pruned)}")
        return {"errors": [], "pruned": pruned, "housekeeping_errors": steps}
    finally:
        db.close()


def main(argv=None) -> int:
    """The command line. Returns the exit code, so GitHub marks a failed run.

    An hourly run returns 1 when the PurpleAir fetch failed (summary["fetch_error"], see
    fetch_problem; the hour went on with the readings already stored), when no sensor the ZIP codes
    use was current (summary["no_current_data"]), when the model could not be used
    (summary["model_error"]; forecast alerts were off, the alerts from current readings still
    ran), when a ZIP code failed this hour (summary["errors"]; the other ZIP codes were still
    handled), when an email could not be sent (summary["emails"]["error"]) or when a housekeeping
    step failed (summary["housekeeping_errors"]; the other steps still ran), else 0. Its last log
    line then says so, in that order, naming each ZIP code and step that failed with its exception's
    name: "exit code 1: these ZIP codes failed this hour: 75212 (RuntimeError). ZIP codes not listed
    here were handled. These housekeeping steps failed: forecasts (OperationalError). Housekeeping
    steps not listed here ran." A fetch failure comes first: "exit code 1: no sensor could be read
    from PurpleAir this hour (40 failed); this hour went on with the readings already stored."
    Emails that failed are counted by reason: "3 emails could not be sent (resend 429
    daily_quota_exceeded: 3); the next hours try again." Subscriptions that
    could not be read do not by themselves make it return 1.
    --force-test-alert returns 1 when its email could not be sent (its log line says why).

    Without PURPLEAIR_API_KEY, but with DATABASE_URL, it runs only the housekeeping
    (housekeeping_only), so the privacy promises (IP hashes blanked after an hour, sign-up records
    deleted after a day, expired sign-ups deleted) do not wait for the key; it returns 1 if a
    housekeeping step failed. Without DATABASE_URL it does nothing and returns 0.

    An error that stops the hourly run (a failure before the ZIP loop) or --force-test-alert (such
    as a message log row that could not be written, raised after the sample went out) also means
    exit code 1. In GitHub Actions, whose logs are public, main() catches it, logs one line with
    the exception's name and its place in our code (as where_raised gives it), such as "exit code
    1: the hourly run failed (OperationalError) at run_hourly.py:667 in run > db.py:172 in connect
    > db.py:207 in _connect_postgres", never the exception's message (a database error can name
    the host and the database user), and returns 1. Anywhere else the error is raised, so the
    person running the job sees the full traceback, and Python exits with code 1.

    KeyboardInterrupt and SystemExit are never caught for good: --force-test-alert's own checks (a
    five-digit Dallas County ZIP code, ALERTS_TEST_INBOX set) stop it with SystemExit and their
    message, and a KeyboardInterrupt (Ctrl-C, or a SIGINT, which a cancelled job can get) stops
    the job. In GitHub Actions main() first sets their __suppress_context__: a KeyboardInterrupt
    that comes while an error is being handled, such as during the housekeeping after a failed
    hour, would otherwise make Python print that error too, message and all."""
    ap = argparse.ArgumentParser(description="Shared Skies Alerts hourly engine")
    ap.add_argument("--force-test-alert", metavar="ZIP", help="send one sample alert for this ZIP to ALERTS_TEST_INBOX")
    a = ap.parse_args(argv)
    failure = None
    try:
        if a.force_test_alert:
            return 1 if force_test_alert(a.force_test_alert.strip())["error"] else 0
        missing = configured()
        if missing == ["PURPLEAIR_API_KEY"]:
            # Nothing to read or forecast, but the database still gets its housekeeping.
            log("not configured (PURPLEAIR_API_KEY unset); housekeeping only")
            summary = housekeeping_only()
        elif missing:
            log(f"not configured ({', '.join(missing)} unset); nothing to do")
            return 0
        else:
            summary = run()
    except Exception as e:                           # not KeyboardInterrupt or SystemExit
        if not in_github_actions():
            raise                                    # a private terminal: the full traceback
        failure = e
    except BaseException as e:                       # KeyboardInterrupt or SystemExit: never caught for good
        if in_github_actions():
            e.__suppress_context__ = True            # Python then leaves out the error it interrupted
        raise
    if failure is not None:
        # Named and logged after the except block: an error or an interrupt here would otherwise
        # carry the caught exception, which Python prints, message and all.
        what = "--force-test-alert" if a.force_test_alert else "the hourly run"
        log(f"exit code 1: {what} failed ({type(failure).__name__}) at {where_raised(failure)}")
        return 1
    errors = summary.get("errors") or []
    steps = summary.get("housekeeping_errors") or []
    fetch = summary.get("fetch_error")
    model = summary.get("model_error")
    no_current = summary.get("no_current_data")
    unsent = (summary.get("emails") or {}).get("error", 0)
    if not errors and not steps and not fetch and not model and not no_current and not unsent:
        return 0
    said = []
    if fetch:
        said.append(f"{fetch}; this hour went on with the readings already stored.")
    if no_current:
        said.append(f"every ZIP code shows No current data: each sensor the ZIP codes use is more than "
                    f"{C.STALE_H} hours out of date.")
    if model:
        said.append(f"the model could not be used ({model}); forecast alerts were off this hour, and the "
                    f"alerts from current readings still ran.")
    if errors:
        failed = ", ".join(f"{e['zip']} ({e['error']})" for e in errors)
        said.append(f"these ZIP codes failed this hour: {failed}. ZIP codes not listed here were handled.")
    if unsent:
        said.append(f"{plural_emails(unsent)} could not be sent ({refused_text(summary.get('emails_refused'))}); "
                    f"the next hours try again.")
    if steps:
        failed = ", ".join(f"{e['table']} ({e['error']})" for e in steps)
        said.append(f"these housekeeping steps failed: {failed}. Housekeeping steps not listed here ran.")
    # Each part after the first starts a new sentence.
    log("exit code 1: " + " ".join([said[0]] + [part[0].upper() + part[1:] for part in said[1:]]))
    return 1


if __name__ == "__main__":
    sys.exit(main())
