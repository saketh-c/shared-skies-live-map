"""A synthetic hourly panel with the same layout as alerts.dataset.build_panel,
for end-to-end tests of the table, training and evaluation code (no downloads)."""
from __future__ import annotations

import numpy as np
import pandas as pd

from alerts import config as C
from alerts import features as F
from alerts.dataset import hour_grid


def make_panel(n_sensors: int = 6, seed: int = 0, episodes_per_year: int = 14) -> dict:
    rng = np.random.default_rng(seed)
    times = hour_grid()
    T = len(times)
    local = times.tz_convert(C.LOCAL_TZ)
    # sensors around downtown Dallas: two pairs within 1.5 km, the rest 3 to 8 km apart
    base = np.array([32.78, -96.80])
    offs = np.array([[0, 0], [0.008, 0.006], [0.05, -0.04], [0.056, -0.034], [-0.06, 0.03], [0.02, 0.07],
                     [-0.03, -0.07], [0.07, 0.02]])[:n_sensors]
    lat, lon = base[0] + offs[:, 0], base[1] + offs[:, 1]
    hours = local.hour.to_numpy()
    diurnal = 2.0 * np.cos(2 * np.pi * (hours - 7) / 24.0)
    regional = np.zeros(T)
    n_ep = int(episodes_per_year * T / 8766)
    for start in rng.integers(24, T - 48, size=n_ep):
        length = int(rng.integers(6, 30))
        peak = float(rng.uniform(30, 90))
        ramp = np.minimum(1.0, np.arange(length) / 5.0)
        regional[start:start + length] += peak * ramp
    fw = F.fireworks_flag(local).astype(float)
    pm_true = np.empty((T, n_sensors))
    for s in range(n_sensors):
        noise = rng.normal(0, 1.5, T)
        local_spikes = np.zeros(T)
        for start in rng.integers(0, T - 10, size=n_ep // 2):
            local_spikes[start:start + int(rng.integers(2, 6))] += rng.uniform(20, 60)
        pm_true[:, s] = np.maximum(0.5, 8 + diurnal + regional + 40 * fw + local_spikes + noise)
    rh = np.clip(55 + 20 * np.sin(2 * np.pi * (hours - 15) / 24.0)[:, None] + rng.normal(0, 5, (T, n_sensors)), 5, 100)
    pa = (pm_true - C.CORR_INTERCEPT - C.CORR_RH * rh) / C.CORR_SLOPE
    a = pa * (1 + rng.normal(0, 0.03, (T, n_sensors)))
    b = pa * (1 + rng.normal(0, 0.03, (T, n_sensors)))
    gaps = rng.random((T, n_sensors)) < 0.03
    a[gaps] = np.nan
    a[rng.random((T, n_sensors)) < 0.002] *= 4          # occasional channel faults
    hum = rh.copy()
    hum[rng.random((T, n_sensors)) < 0.05] = np.nan
    wx = {"w_temp": 20 + 10 * np.sin(2 * np.pi * (hours - 15) / 24.0)[:, None] + np.zeros((T, n_sensors)),
          "w_rh": rh + rng.normal(0, 3, (T, n_sensors)),
          "w_wind_speed": np.abs(rng.normal(12, 5, (T, n_sensors))),
          "w_wind_dir": (180 + 60 * np.sin(np.arange(T) / 50.0))[:, None] + np.zeros((T, n_sensors)),
          "w_precip": np.where(rng.random((T, n_sensors)) < 0.05, rng.exponential(1.0, (T, n_sensors)), 0.0),
          "w_blh": np.abs(rng.normal(800, 300, (T, n_sensors)))}
    wx["w_blh"][: 4368] = np.nan
    cc = F.clean_and_correct(a, b, hum, wx["w_rh"])
    pm = cc["pm"]
    return {"times": times, "ids": np.arange(1001, 1001 + n_sensors, dtype=np.int64), "lat": lat, "lon": lon,
            "cells": ["x"] * n_sensors, "county": ["113"] * (n_sensors - 2) + ["439", "085"],
            "a": a, "b": b, "humidity": hum, "pm": pm, "nowcast": F.nowcast_wide(pm),
            "rh_sensor": cc["rh_sensor"], "rh_used": cc["rh_used"], "weather": wx, "missing": cc["missing"],
            "disagree": cc["disagree"], "above_range": cc["above_range"], "rh_fallback": cc["rh_fallback"],
            "off_grid_rows": 0}
