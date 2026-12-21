"""PM2.5 cleaning, the EPA PurpleAir correction, the NowCast and the AQI.

These are the exact rules the report states (spec 1.3), plus one range rule:
  * drop an hour if either channel is missing;
  * drop an hour if |A - B| > 5 µg/m³ AND |A - B| / mean(A, B) > 61%;
  * drop an hour if either channel is above 1,000 µg/m³ (config.PA_CF1_MAX; not
    in the spec, see DIFFERENCES_FROM_SPEC.md);
  * PA_cf1 = mean(A, B); RH = the sensor's humidity, else Open-Meteo's;
  * PM2.5 = 0.524 * PA_cf1 - 0.0862 * RH + 5.75, clipped at 0
    (EPA U.S.-wide correction, Barkjohn et al. 2021);
  * NowCast over the 12 most recent hours, at least 2 of the 3 most recent
    valid, weight w = 1 - (max - min) / max floored at 0.5, truncated to 0.1;
  * AQI from EPA's 2024 PM2.5 breakpoints (EPA-454/B-24-002), rounded.
"""
from __future__ import annotations

import math
from typing import Iterable, Optional, Sequence

import numpy as np

from . import config as C

# EPA 2024 PM2.5 breakpoints: (C_lo, C_hi, I_lo, I_hi, category, color)
BREAKPOINTS = (
    (0.0, 9.0, 0, 50, "Good", "#00E400"),
    (9.1, 35.4, 51, 100, "Moderate", "#FFFF00"),
    (35.5, 55.4, 101, 150, "Unhealthy for Sensitive Groups", "#FF7E00"),
    (55.5, 125.4, 151, 200, "Unhealthy", "#FF0000"),
    (125.5, 225.4, 201, 300, "Very Unhealthy", "#8F3F97"),
    (225.5, 325.4, 301, 500, "Hazardous", "#7E0023"),
)
CATEGORY_KEYS = ("good", "moderate", "usg", "unhealthy", "very_unhealthy", "hazardous")


# ── Cleaning ─────────────────────────────────────────────────────────────────
def ab_agree(a, b):
    """True where both channels are present and agree (EPA rule), elementwise.
    An hour is dropped when either channel is missing, or when
    |A-B| > 5 AND |A-B| / mean(A,B) > 0.61."""
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    present = np.isfinite(a) & np.isfinite(b)
    diff = np.abs(a - b)
    mean = (a + b) / 2.0
    with np.errstate(divide="ignore", invalid="ignore"):
        rel = np.where(mean > 0, diff / mean, np.inf)
    disagree = (diff > C.AB_ABS_DIFF) & (rel > C.AB_REL_DIFF)
    return present & ~disagree


def in_range(a, b):
    """True where neither channel is above config.PA_CF1_MAX (1,000 µg/m³), elementwise.
    A missing channel is not above the range (the A/B rule drops that hour anyway)."""
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    with np.errstate(invalid="ignore"):
        return ~((a > C.PA_CF1_MAX) | (b > C.PA_CF1_MAX))


def pa_cf1(a, b):
    """mean(A, B) where the hour passes the A/B rule and the range rule, NaN elsewhere."""
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    return np.where(ab_agree(a, b) & in_range(a, b), (a + b) / 2.0, np.nan)


def epa_correction(pa_cf1_value, rh):
    """EPA U.S.-wide PurpleAir correction (Barkjohn et al. 2021), clipped at 0.
    NaN when either input is NaN."""
    x = np.asarray(pa_cf1_value, dtype=float)
    h = np.asarray(rh, dtype=float)
    pm = C.CORR_SLOPE * x + C.CORR_RH * h + C.CORR_INTERCEPT
    return np.where(np.isfinite(pm), np.maximum(pm, 0.0), np.nan)


def corrected_pm25(a, b, sensor_rh, fallback_rh):
    """Clean the channels, pick the humidity, correct. Returns (pm25, rh_used)."""
    s = np.asarray(sensor_rh, dtype=float)
    f = np.asarray(fallback_rh, dtype=float)
    rh = np.where(np.isfinite(s), s, f)
    return epa_correction(pa_cf1(a, b), rh), rh


# ── NowCast ──────────────────────────────────────────────────────────────────
def truncate1(x: float) -> float:
    """Truncate to 0.1 (EPA truncates the PM2.5 NowCast). round() first so a
    value like 28.4 stored as 28.399999999 is not cut to 28.3."""
    return math.floor(round(x * 10.0, 6)) / 10.0


def nowcast(recent: Sequence[Optional[float]]) -> Optional[float]:
    """EPA PM2.5 NowCast. `recent[i]` is the hourly value i hours ago (i = 0 is
    the current hour); only the first 12 are used. None or NaN marks a missing
    hour. Returns None when fewer than 2 of the 3 most recent hours are valid."""
    vals = [None if v is None or not np.isfinite(v) else float(v) for v in list(recent)[:12]]
    vals += [None] * (12 - len(vals))
    if sum(v is not None for v in vals[:3]) < 2:
        return None
    valid = [(i, v) for i, v in enumerate(vals) if v is not None]
    hi = max(v for _, v in valid)
    lo = min(v for _, v in valid)
    w = 1.0 if hi <= 0 else 1.0 - (hi - lo) / hi
    w = max(w, 0.5)
    num = sum((w ** i) * v for i, v in valid)
    den = sum(w ** i for i, _ in valid)
    return truncate1(num / den)


def nowcast_series(hourly: np.ndarray) -> np.ndarray:
    """NowCast at every hour of one sensor's regular hourly series (NaN = missing).
    Element t uses hours t, t-1, ..., t-11."""
    x = np.asarray(hourly, dtype=float)
    n = len(x)
    out = np.full(n, np.nan)
    for t in range(n):
        lo = max(0, t - 11)
        window = x[lo:t + 1][::-1]       # window[i] = value i hours ago
        v = nowcast(window)
        if v is not None:
            out[t] = v
    return out


# ── AQI ──────────────────────────────────────────────────────────────────────
def _band(c: float):
    for row in BREAKPOINTS:
        if c <= row[1]:
            return row
    return BREAKPOINTS[-1]


def aqi(conc: Optional[float]) -> Optional[int]:
    """AQI for a PM2.5 concentration (µg/m³), EPA 2024 breakpoints. The
    concentration is truncated to 0.1 first; the result is rounded half up.
    Above 325.4 the Hazardous slope is extended (EPA calls AQI > 500 "beyond
    the AQI")."""
    if conc is None or not np.isfinite(conc):
        return None
    c = truncate1(max(float(conc), 0.0))
    c_lo, c_hi, i_lo, i_hi, _, _ = _band(c)
    return int(math.floor((i_hi - i_lo) / (c_hi - c_lo) * (c - c_lo) + i_lo + 0.5))


def category(conc: Optional[float]) -> Optional[dict]:
    """{'key', 'name', 'color'} for a PM2.5 concentration, or None."""
    if conc is None or not np.isfinite(conc):
        return None
    c = truncate1(max(float(conc), 0.0))
    row = _band(c)
    i = BREAKPOINTS.index(row)
    return {"key": CATEGORY_KEYS[i], "name": row[4], "color": row[5]}
