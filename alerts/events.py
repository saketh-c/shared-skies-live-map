"""Events, the hour-by-hour alert simulation and its scores (spec 1.8).

Definitions (these are in the report, so they are implemented literally):
* Event: a run of hours with NowCast >= 35.5 at a sensor; runs separated by 2
  hours or less are merged; the onset is the first hour of the merged run.
* Alerts are simulated hour by hour with a cooldown of 6 hours per sensor and
  level: an alert can fire at hour t only if the last one was at t-6 or earlier.
* Hit: the event got an alert in the 3 hours before onset or at onset
  (onset-3 <= alert hour <= onset). Hit rate = hits / events.
* Lead time: onset minus the first alert in that window, in hours; the median
  is taken over hits.
* False alarm: an alert issued outside any event (not between an event's onset
  and its last hour) with no event onset in the next 3 hours (alert+1 to
  alert+3). False-alarm share = false alarms / alerts issued outside events.
"""
from __future__ import annotations

import numpy as np

from . import config as C

# How the early alert behind a warned-earlier miss was itself scored (see score_sensor).
EARLY_ALERT_KINDS = ("false_alarm", "during_event", "followed_by_onset", "not_scored")


def find_events(nowcast: np.ndarray, threshold: float = C.LEVEL1,
                merge_gap: int = C.EVENT_MERGE_GAP_H) -> list[dict]:
    """Events in a (T,) or (T, S) NowCast array. Returns dicts with col (sensor
    column), onset and end (row indices, end inclusive), peak and high_hours."""
    x = np.asarray(nowcast, dtype=float)
    if x.ndim == 1:
        x = x[:, None]
    out = []
    for s in range(x.shape[1]):
        high = np.where(np.isfinite(x[:, s]), x[:, s] >= threshold, False)
        if not high.any():
            continue
        h = np.concatenate([[False], high, [False]]).astype(np.int8)
        d = np.diff(h)
        starts = np.flatnonzero(d == 1)
        ends = np.flatnonzero(d == -1) - 1
        runs = []
        for a, b in zip(starts, ends):
            if runs and a - runs[-1][1] - 1 <= merge_gap:
                runs[-1][1] = b
            else:
                runs.append([a, b])
        for a, b in runs:
            seg = x[a:b + 1, s]
            out.append({"col": s, "onset": int(a), "end": int(b), "peak": float(np.nanmax(seg)),
                        "high_hours": int(high[a:b + 1].sum())})
    return out


def simulate(trigger: np.ndarray, cooldown: int = C.COOLDOWN_H) -> np.ndarray:
    """Rows where an alert fires, given a (T,) boolean trigger and the cooldown."""
    fired, last = [], -10**9
    for t in np.flatnonzero(np.asarray(trigger, dtype=bool)):
        if t - last >= cooldown:
            fired.append(t)
            last = t
    return np.array(fired, dtype=np.int64)


def score_sensor(events: list[dict], alerts: np.ndarray, window: int = C.HORIZON_H,
                 t_lo: int = 0, t_hi: int | None = None, n_rows: int | None = None) -> dict:
    """Score one sensor's alerts against its events.

    Only events with onset in [t_lo, t_hi) count, and only alerts issued in
    [t_lo, t_hi) whose next `window` hours are inside the data (< n_rows) count
    toward false alarms. Returns per-event and per-alert records.

    A miss is `warned_earlier` when an alert came 4 or 5 hours before onset: its
    6-hour cooldown blocked any alert inside the window. Such a miss also gets
    `early_alert`, which says how the latest of those early alerts was scored:
      "false_alarm"        counted as a false alarm
      "during_event"       it came during an earlier event at the same sensor, so it
                           is neither a false alarm nor in the false-alarm share
      "followed_by_onset"  another event at the same sensor began 1 to `window` hours
                           after it, so it was a hit for that event
      "not_scored"         issued before t_lo, so it is not among the scored alerts
    Every other event has early_alert None."""
    alerts = np.asarray(alerts, dtype=np.int64)
    t_hi = t_hi if t_hi is not None else (n_rows if n_rows is not None else 10**12)
    n_rows = n_rows if n_rows is not None else t_hi
    onsets = np.array([e["onset"] for e in events], dtype=np.int64)
    al_out = []
    for a in alerts:
        if not (t_lo <= a < t_hi) or a + window >= n_rows:
            continue
        during = any(e["onset"] <= a <= e["end"] for e in events)
        if during:
            al_out.append({"t": int(a), "during_event": True, "false_alarm": None})
            continue
        followed = bool(((onsets >= a + 1) & (onsets <= a + window)).any())
        al_out.append({"t": int(a), "during_event": False, "false_alarm": not followed})
    scored = {r["t"]: r for r in al_out}
    ev_out = []
    for e in events:
        if not (t_lo <= e["onset"] < t_hi):
            continue
        inwin = alerts[(alerts >= e["onset"] - window) & (alerts <= e["onset"])]
        hit = inwin.size > 0
        # A miss can come from an alert just before the window: one issued 4 or 5
        # hours before onset starts the 6-hour cooldown and blocks a second alert.
        early = alerts[(alerts >= e["onset"] - (C.COOLDOWN_H - 1)) & (alerts < e["onset"] - window)]
        warned = bool(not hit and early.size > 0)
        ev_out.append({"onset": e["onset"], "end": e["end"], "peak": e["peak"], "hit": bool(hit),
                       "lead": int(e["onset"] - inwin.min()) if hit else None,
                       "warned_earlier": warned,
                       "early_alert": _scored_as(scored.get(int(early.max()))) if warned else None})
    return {"events": ev_out, "alerts": al_out}


def _scored_as(record: dict | None) -> str:
    """How an alert was scored, from its alert record (None: it was not scored)."""
    if record is None:
        return "not_scored"
    if record["during_event"]:
        return "during_event"
    return "false_alarm" if record["false_alarm"] else "followed_by_onset"


def summarise(events: list[dict], alerts: list[dict]) -> dict:
    """Hit rate, median lead over hits and false-alarm share from pooled records.
    misses_warned_earlier_<kind> splits misses_warned_earlier by how the early
    alert was scored (EARLY_ALERT_KINDS, see score_sensor); the four add up to it."""
    n_ev = len(events)
    hits = [e for e in events if e["hit"]]
    outside = [a for a in alerts if not a["during_event"]]
    fa = [a for a in outside if a["false_alarm"]]
    leads = [e["lead"] for e in hits]
    early = [e.get("early_alert") for e in events if e.get("warned_earlier")]
    return {
        "events": n_ev,
        "hits": len(hits),
        "hits_lead_ge_1h": sum(1 for v in leads if v >= 1),
        "misses_warned_earlier": len(early),
        **{f"misses_warned_earlier_{k}": early.count(k) for k in EARLY_ALERT_KINDS},
        "hit_rate": (len(hits) / n_ev) if n_ev else None,
        "median_lead_h": float(np.median(leads)) if leads else None,
        "alerts": len(alerts),
        "alerts_outside_events": len(outside),
        "false_alarms": len(fa),
        "false_alarm_share": (len(fa) / len(outside)) if outside else None,
    }


def bootstrap(events: list[dict], alerts: list[dict], n: int = 2000, seed: int = C.SEED) -> dict:
    """Percentile 95% intervals, resampling whole local days (events cluster:
    one smoke plume or one night of fireworks reaches many sensors at once).
    Each record needs a 'day' key."""
    rng = np.random.default_rng(seed)
    days = sorted({r["day"] for r in events} | {r["day"] for r in alerts})
    if not days:
        return {}
    ev_by = {d: [] for d in days}
    al_by = {d: [] for d in days}
    for r in events:
        ev_by[r["day"]].append(r)
    for r in alerts:
        al_by[r["day"]].append(r)
    stats = {"hit_rate": [], "median_lead_h": [], "false_alarm_share": []}
    for _ in range(n):
        pick = rng.integers(0, len(days), size=len(days))
        ev = [r for i in pick for r in ev_by[days[i]]]
        al = [r for i in pick for r in al_by[days[i]]]
        s = summarise(ev, al)
        for k in stats:
            if s[k] is not None:
                stats[k].append(s[k])
    out = {}
    for k, v in stats.items():
        out[k] = [float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5))] if len(v) >= 20 else None
    out["resamples"] = n
    out["unit"] = "local day"
    out["days"] = len(days)
    return out
