"""Cleaning, correction, NowCast and forecast features (spec 1.3 and 1.5).

Training (alerts.dataset) and the hourly job (alerts.run_hourly) both call this
module, so the two can never drift apart.

Data layout. Everything works on "wide" arrays: one row per UTC hour (a
complete hourly grid, no gaps), one column per sensor. Hour t is the PurpleAir
hourly average that starts at t (time_stamp t covers t to t+1 h), so its value
exists at the end of the hour. Features "at hour t" use only hours <= t, plus
the weather at t+1 h (the end of hour t, when the forecast is made).

Feature list (spec 1.5):
* own sensor: corrected PM2.5 at lags 0 to 11; NowCast; least-squares slope over
  the last 3 hours (hours t-3..t) and the last 6 hours (t-6..t); max over the
  last 12 hours; standard deviation over the last 6 hours (t-5..t); the sensor's
  own relative humidity.
* neighbors: mean, max and count of the current corrected PM2.5 of the other
  sensors within 2 km and within 10 km, and their mean 1-hour change.
* upwind: mean current PM2.5 of sensors within 10 km whose bearing from this
  sensor is within 45 degrees of the direction the wind comes from.
* weather: temperature, RH, wind speed, wind direction (sin, cos),
  precipitation, boundary layer height.
* time (local, America/Chicago): hour of day (sin, cos), day of week, month and
  a fireworks flag.
"""
from __future__ import annotations

import warnings
from datetime import timedelta

import numpy as np
import pandas as pd

from . import config as C
from .geo import angle_diff_deg, bearing_deg, haversine_km

NOWCAST_HOURS = 12
LAGS = tuple(range(12))
FIREWORKS_DAYS = ((7, 3), (7, 4), (7, 5), (12, 31), (1, 1))   # (month, day) whose evening counts
EVENING_FROM_H, OVERNIGHT_TO_H = 18, 6                         # 18:00-23:59 and the next 00:00-05:59

FEATURES = (
    [f"pm_lag{k}" for k in LAGS]
    + ["nowcast", "slope_3h", "slope_6h", "max_12h", "std_6h", "rh_sensor"]
    + ["nbr2_mean", "nbr2_max", "nbr2_count", "nbr2_change1h",
       "nbr10_mean", "nbr10_max", "nbr10_count", "nbr10_change1h", "upwind_mean"]
    + ["w_temp", "w_rh", "w_wind_speed", "w_wind_dir_sin", "w_wind_dir_cos", "w_precip", "w_blh"]
    + ["hour_sin", "hour_cos", "day_of_week", "month", "fireworks"]
)
WEATHER_VARS = ("w_temp", "w_rh", "w_wind_speed", "w_wind_dir", "w_precip", "w_blh")


# ── Cleaning and correction (spec 1.3) ───────────────────────────────────────
def valid_rh(h):
    """Sensor humidity counts only inside (0, 100] %; anything else is missing."""
    h = np.asarray(h, dtype=float)
    return np.where((h > 0) & (h <= 100), h, np.nan)


def clean_and_correct(a, b, humidity, fallback_rh, cf1_max: float | None = C.PA_CF1_MAX):
    """Arrays of channel A and B cf_1 PM2.5, sensor humidity and the Open-Meteo
    RH fallback (any equal shapes) -> dict of arrays (cf1_max=None turns the range
    rule off; only the dataset summary does that, to count what the rule changes):
      pm: corrected PM2.5 (NaN when the hour is dropped), clipped at 0
      missing: either channel missing; disagree: both present but the A/B rule failed
      above_range: the A/B rule passed but a channel is above C.PA_CF1_MAX
      rh_used: the RH that went into the correction; rh_fallback: True if Open-Meteo's
    The hour is dropped if either channel is missing, or if |A-B| > 5 AND
    |A-B| / mean(A, B) > 61%, or (the range rule, added to the spec's rules) if
    either channel is above 1,000 µg/m³. Then PM25 = 0.524*PA_cf1 - 0.0862*RH + 5.75.
    The three drop flags never overlap, so their counts add up."""
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    missing = ~(np.isfinite(a) & np.isfinite(b))
    with np.errstate(invalid="ignore", divide="ignore"):
        diff = np.abs(a - b)
        mean = (a + b) / 2.0
        rel = np.where(mean > 0, diff / mean, np.where(diff > 0, np.inf, 0.0))
        disagree = ~missing & (diff > C.AB_ABS_DIFF) & (rel > C.AB_REL_DIFF)
        above_range = (~missing & ~disagree & ((a > cf1_max) | (b > cf1_max)) if cf1_max is not None
                       else np.zeros(missing.shape, dtype=bool))
    channels_ok = ~missing & ~disagree & ~above_range
    rh_s = valid_rh(humidity)
    rh_f = np.asarray(fallback_rh, dtype=float)
    use_fb = ~np.isfinite(rh_s)
    rh = np.where(use_fb, rh_f, rh_s)
    ok = channels_ok & np.isfinite(rh)
    pm = np.where(ok, np.maximum(C.CORR_SLOPE * mean + C.CORR_RH * rh + C.CORR_INTERCEPT, 0.0), np.nan)
    return {"pm": pm, "missing": missing, "disagree": disagree, "above_range": above_range, "rh_used": rh,
            "rh_fallback": use_fb & channels_ok, "rh_sensor": rh_s}


def not_clean_hours(a, b, pm):
    """Per sensor (column): the hours in which either channel read C.NOT_CLEAN_CF1 or more, and how
    many of them passed the cleaning rules. a, b: the channels' cf_1; pm: clean_and_correct's."""
    a, b, pm = (np.asarray(x, dtype=float) for x in (a, b, pm))
    with np.errstate(invalid="ignore"):
        not_clean = np.fmax(a, b) >= C.NOT_CLEAN_CF1
    return not_clean.sum(axis=0), (not_clean & np.isfinite(pm)).sum(axis=0)


def mostly_fails(hours, passed):
    """True where a sensor had at least C.NOT_CLEAN_MIN_HOURS such hours and fewer than half passed."""
    hours, passed = np.asarray(hours), np.asarray(passed)
    return (hours >= C.NOT_CLEAN_MIN_HOURS) & (2 * passed < hours)


# ── NowCast (spec 1.3) ───────────────────────────────────────────────────────
def truncate1(x):
    """Truncate to 0.1 (vectorised; the round guards against float error, as in alerts.aqi)."""
    return np.floor(np.round(np.asarray(x, dtype=float) * 10.0, 6)) / 10.0


def shifted(x: np.ndarray, k: int) -> np.ndarray:
    """x shifted along axis 0 so that row t holds row t-k (k > 0: the past;
    k < 0: the future), padded with NaN."""
    x = np.asarray(x, dtype=float)
    if k == 0:
        return x
    out = np.full(x.shape, np.nan)
    n = x.shape[0]
    if abs(k) >= n:
        return out
    if k > 0:
        out[k:] = x[:n - k]
    else:
        out[:n + k] = x[-k:]
    return out


def nowcast_wide(pm: np.ndarray) -> np.ndarray:
    """EPA NowCast at every hour and sensor of a wide (hours x sensors) array of
    hourly PM2.5 (NaN = missing). Uses hours t..t-11; needs at least 2 of the 3
    most recent; w = 1 - (max-min)/max over the valid values, floored at 0.5;
    NowCast = sum(w^i c_i) / sum(w^i) over valid hours, i = hours ago; truncated to 0.1."""
    x = np.asarray(pm, dtype=float)
    if x.ndim == 1:
        return nowcast_wide(x[:, None])[:, 0]
    out = np.full(x.shape, np.nan)
    for s in range(x.shape[1]):
        col = x[:, s]
        win = np.stack([shifted(col, i) for i in range(NOWCAST_HOURS)])      # (12, T): win[i, t] = c(t-i)
        valid = np.isfinite(win)
        complete = valid[:3].sum(axis=0) >= 2
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", category=RuntimeWarning)
            mx = np.nanmax(np.where(valid, win, -np.inf), axis=0)
            mn = np.nanmin(np.where(valid, win, np.inf), axis=0)
            w = np.where(mx > 0, 1.0 - (mx - mn) / np.where(mx > 0, mx, 1.0), 1.0)
        w = np.maximum(w, 0.5)
        powers = np.stack([w ** i for i in range(NOWCAST_HOURS)])
        powers = np.where(valid, powers, 0.0)
        num = (powers * np.where(valid, win, 0.0)).sum(axis=0)
        den = powers.sum(axis=0)
        with np.errstate(invalid="ignore", divide="ignore"):
            nc = num / den
        out[:, s] = np.where(complete & (den > 0), truncate1(nc), np.nan)
    return out


# ── Labels (spec 1.4) ────────────────────────────────────────────────────────
def future_max(nowcast: np.ndarray, horizon: int = C.HORIZON_H) -> np.ndarray:
    """max(NowCast at t+1..t+horizon); NaN if any of those hours is missing."""
    x = np.asarray(nowcast, dtype=float)
    fut = np.stack([shifted(x, -k) for k in range(1, horizon + 1)])
    return np.where(np.isfinite(fut).all(axis=0), np.where(np.isfinite(fut), fut, -np.inf).max(axis=0), np.nan)


def labels(nowcast: np.ndarray, threshold: float, horizon: int = C.HORIZON_H) -> np.ndarray:
    """1.0 if max(NowCast t+1..t+horizon) >= threshold, 0.0 if below, NaN if any hour is missing."""
    fm = future_max(nowcast, horizon)
    return np.where(np.isfinite(fm), (fm >= threshold).astype(float), np.nan)


def fresh(pm: np.ndarray, stale_h: int = C.STALE_H) -> np.ndarray:
    """True where the sensor's latest valid hour is at most `stale_h` hours old."""
    x = np.asarray(pm, dtype=float)
    out = np.isfinite(x)
    for k in range(1, stale_h + 1):
        out |= np.isfinite(shifted(x, k))
    return out


# ── Geometry between sensors ─────────────────────────────────────────────────
def neighbor_geometry(lat, lon):
    """Pairwise distance (km) and bearing (degrees, from row sensor to column
    sensor) for sensors at lat/lon. The diagonal distance is +inf (never a neighbor)."""
    lat = np.asarray(lat, dtype=float)
    lon = np.asarray(lon, dtype=float)
    d = haversine_km(lat[:, None], lon[:, None], lat[None, :], lon[None, :])
    np.fill_diagonal(d, np.inf)
    brg = bearing_deg(lat[:, None], lon[:, None], lat[None, :], lon[None, :])
    return d, brg


# ── Small vectorised helpers ─────────────────────────────────────────────────
def _window(col: np.ndarray, n: int) -> np.ndarray:
    """(n, T): row i holds col shifted by i (i hours ago)."""
    return np.stack([shifted(col, i) for i in range(n)])


def _ls_slope(win: np.ndarray) -> np.ndarray:
    """Least-squares slope (per hour) of a (n, T) window where row i is i hours
    ago; NaN where fewer than 2 values are valid."""
    n_h = win.shape[0]
    x = -np.arange(n_h, dtype=float)[:, None]          # hours relative to t (0, -1, ...)
    m = np.isfinite(win)
    y = np.where(m, win, 0.0)
    n = m.sum(axis=0).astype(float)
    sx = (m * x).sum(axis=0)
    sy = y.sum(axis=0)
    sxx = (m * x * x).sum(axis=0)
    sxy = (x * y).sum(axis=0)
    den = n * sxx - sx * sx
    with np.errstate(invalid="ignore", divide="ignore"):
        s = (n * sxy - sx * sy) / den
    return np.where((n >= 2) & (den > 0), s, np.nan)


def _nan_stat(fn, a, axis, min_count=1):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        v = fn(a, axis=axis)
    cnt = np.isfinite(a).sum(axis=axis)
    return np.where(cnt >= min_count, v, np.nan)


def fireworks_flag(local_times: pd.DatetimeIndex) -> np.ndarray:
    """1 for evening (18:00-23:59) hours of Jul 3, 4, 5, Dec 31 and Jan 1, and
    for the overnight hours (00:00-05:59) that follow each of those evenings."""
    lt = pd.DatetimeIndex(local_times)
    eve = lt.hour >= EVENING_FROM_H
    night = lt.hour < OVERNIGHT_TO_H
    prev = lt - pd.Timedelta(days=1)
    def on(days, idx):
        return np.isin(idx.month * 100 + idx.day, [m * 100 + d for m, d in days])
    return ((eve & on(FIREWORKS_DAYS, lt)) | (night & on(FIREWORKS_DAYS, prev))).astype(np.int8)


def time_features(times_utc: pd.DatetimeIndex) -> pd.DataFrame:
    lt = pd.DatetimeIndex(times_utc).tz_convert(C.LOCAL_TZ)
    h = lt.hour.to_numpy()
    return pd.DataFrame({
        "hour_sin": np.sin(2 * np.pi * h / 24.0),
        "hour_cos": np.cos(2 * np.pi * h / 24.0),
        "day_of_week": lt.dayofweek.to_numpy(),
        "month": lt.month.to_numpy(),
        "fireworks": fireworks_flag(lt),
    })


# ── The feature builder ──────────────────────────────────────────────────────
def build(times_utc: pd.DatetimeIndex, sensor_ids, lat, lon, pm: np.ndarray, rh_sensor: np.ndarray,
          weather: dict, rows: np.ndarray, nowcast: np.ndarray | None = None) -> pd.DataFrame:
    """Features for every (hour, sensor) where `rows` is True.

    times_utc: complete hourly UTC grid (length T). sensor_ids, lat, lon: length S.
    pm, rh_sensor: (T, S) corrected PM2.5 and the sensor's own humidity (NaN = missing).
    weather: {name: (T, S)} for WEATHER_VARS, already aligned so that row t holds
      the weather at the end of hour t (t+1 h).
    rows: (T, S) bool, which (hour, sensor) pairs to return.
    nowcast: (T, S) NowCast; computed from pm if not given.
    Returns a DataFrame with time_utc, sensor_index and FEATURES, one row per True in rows."""
    times_utc = pd.DatetimeIndex(times_utc)
    T, S = pm.shape
    assert len(times_utc) == T and len(sensor_ids) == S and rows.shape == (T, S)
    if T > 1:
        steps = np.diff(times_utc.asi8)
        assert (steps == steps[0]).all() and steps[0] == 3600 * 10**9, "times must be a complete hourly grid"
    nc = nowcast_wide(pm) if nowcast is None else nowcast
    dist, brg = neighbor_geometry(lat, lon)
    tf = time_features(times_utc)
    pm_prev = shifted(pm, 1)
    change = pm - pm_prev                                   # NaN unless both hours valid
    frames = []
    for s in range(S):
        idx = np.flatnonzero(rows[:, s])
        if idx.size == 0:
            continue
        col = pm[:, s]
        f = {}
        win12 = _window(col, 12)
        for k in LAGS:
            f[f"pm_lag{k}"] = win12[k, idx]
        f["nowcast"] = nc[idx, s]
        f["slope_3h"] = _ls_slope(win12[:4])[idx]
        f["slope_6h"] = _ls_slope(win12[:7])[idx]
        f["max_12h"] = _nan_stat(np.nanmax, win12, axis=0)[idx]
        f["std_6h"] = _nan_stat(np.nanstd, win12[:6], axis=0, min_count=2)[idx]
        f["rh_sensor"] = rh_sensor[idx, s]
        for r, tag in ((C.NEIGHBOR_RADII_KM[0], "nbr2"), (C.NEIGHBOR_RADII_KM[1], "nbr10")):
            nb = np.flatnonzero(dist[s] <= r)
            if nb.size:
                v = pm[np.ix_(idx, nb)]
                f[f"{tag}_mean"] = _nan_stat(np.nanmean, v, axis=1)
                f[f"{tag}_max"] = _nan_stat(np.nanmax, v, axis=1)
                f[f"{tag}_count"] = np.isfinite(v).sum(axis=1).astype(float)
                f[f"{tag}_change1h"] = _nan_stat(np.nanmean, change[np.ix_(idx, nb)], axis=1)
            else:
                for k in ("mean", "max", "change1h"):
                    f[f"{tag}_{k}"] = np.full(idx.size, np.nan)
                f[f"{tag}_count"] = np.zeros(idx.size)
        nb = np.flatnonzero(dist[s] <= C.UPWIND_KM)
        wdir = weather["w_wind_dir"][idx, s]
        if nb.size:
            v = pm[np.ix_(idx, nb)]
            up = angle_diff_deg(brg[s, nb][None, :], wdir[:, None]) <= C.UPWIND_HALF_ANGLE_DEG
            up &= np.isfinite(wdir)[:, None]
            f["upwind_mean"] = _nan_stat(np.nanmean, np.where(up, v, np.nan), axis=1)
        else:
            f["upwind_mean"] = np.full(idx.size, np.nan)
        f["w_temp"] = weather["w_temp"][idx, s]
        f["w_rh"] = weather["w_rh"][idx, s]
        f["w_wind_speed"] = weather["w_wind_speed"][idx, s]
        rad = np.radians(wdir)
        f["w_wind_dir_sin"] = np.sin(rad)
        f["w_wind_dir_cos"] = np.cos(rad)
        f["w_precip"] = weather["w_precip"][idx, s]
        f["w_blh"] = weather["w_blh"][idx, s]
        for k in tf.columns:
            f[k] = tf[k].to_numpy()[idx]
        df = pd.DataFrame(f)
        df.insert(0, "sensor_index", np.int64(sensor_ids[s]))
        df.insert(0, "time_utc", times_utc[idx])
        frames.append(df)
    if not frames:
        return pd.DataFrame(columns=["time_utc", "sensor_index", *FEATURES])
    out = pd.concat(frames, ignore_index=True)
    out[FEATURES[:-5]] = out[FEATURES[:-5]].astype(np.float32)
    return out[["time_utc", "sensor_index", *FEATURES]]


def weather_wide(times_utc: pd.DatetimeIndex, cell_frames: dict, sensor_cells: list) -> dict:
    """{var: (T, S)} weather for each sensor from its cell's hourly frame, taken
    at the END of each hour (row t holds the value stamped t+1 h).
    cell_frames: {cell_key: DataFrame with time_utc and WEATHER_VARS}."""
    stamps = pd.DatetimeIndex(times_utc) + pd.Timedelta(hours=1)
    out = {v: np.full((len(stamps), len(sensor_cells)), np.nan) for v in WEATHER_VARS}
    cache = {}
    for s, cell in enumerate(sensor_cells):
        if cell not in cache:
            df = cell_frames.get(cell)
            cache[cell] = None if df is None else df.set_index("time_utc").reindex(stamps)
        df = cache[cell]
        if df is None:
            continue
        for v in WEATHER_VARS:
            out[v][:, s] = df[v].to_numpy(dtype=float)
    return out
