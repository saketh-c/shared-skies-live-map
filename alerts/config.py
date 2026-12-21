"""Constants and environment settings for Shared Skies Alerts.

Every rule the report quotes (thresholds, radii, cooldowns) lives here so the
training pipeline, the hourly job and the API read the same values. Secrets are
read from the environment only and never printed.
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent            # alerts/
REPO = ROOT.parent
DATA = Path(os.environ.get("ALERTS_DATA_DIR", ROOT / "data"))   # gitignored
RAW = DATA / "raw"
GEO = DATA / "geo"
STATIC = ROOT / "static"
MODELS = ROOT / "models"
EVAL = ROOT / "eval"
REPLAY = ROOT / "replay"

LOCAL_TZ = "America/Chicago"

# ── Areas (spec 1.1) ─────────────────────────────────────────────────────────
STATE_FIPS = "48"
TRAINING_COUNTIES = {          # county FIPS -> name (North Texas training area)
    "113": "Dallas", "439": "Tarrant", "085": "Collin", "121": "Denton",
    "397": "Rockwall", "139": "Ellis", "257": "Kaufman", "251": "Johnson",
}
OPERATING_COUNTY = "113"       # Dallas County

# ── History download (spec 1.2) ──────────────────────────────────────────────
HISTORY_START = "2024-01-01"   # local dates, inclusive
HISTORY_END = "2026-11-30"
HISTORY_AVERAGE_MIN = 60
HISTORY_FIELDS = ("pm2.5_cf_1_a", "pm2.5_cf_1_b", "humidity")
HISTORY_MAX_DAYS_PER_CALL = 180   # PurpleAir API reference, Get Sensor History, average=60

# ── Cleaning and correction (spec 1.3; Barkjohn et al. 2021) ─────────────────
AB_ABS_DIFF = 5.0              # µg/m³
AB_REL_DIFF = 0.61             # |A-B| / mean(A,B)
CORR_SLOPE, CORR_RH, CORR_INTERCEPT = 0.524, -0.0862, 5.75

# ── AQI levels ───────────────────────────────────────────────────────────────
LEVEL1 = 35.5                  # orange, Unhealthy for Sensitive Groups
LEVEL2 = 55.5                  # red, Unhealthy
PURPLE = 125.5                 # Very Unhealthy: sent as a level 2 alert with the purple steps

# ── Rules (spec 1.4 to 2) ────────────────────────────────────────────────────
HORIZON_H = 3                  # forecast window: hours t+1..t+3
SENSOR_FIRST_KM = 1.5
NEIGHBOR_RADII_KM = (2.0, 10.0)
UPWIND_KM = 10.0
UPWIND_HALF_ANGLE_DEG = 45.0
COOLDOWN_H = 6
STALE_H = 2
IMPROVING_H = 2
ZIP_BUFFER_KM = 1.5
DISTANCE_NOTE_KM = 2.0
EVENT_MERGE_GAP_H = 2
LEVEL2_MIN_EVENTS = 50
HELD_OUT_SHARE = 0.20
SEED = 42

# ── Splits (spec 1.6; local dates, inclusive) ────────────────────────────────
SPLITS = {
    "train": ("2024-01-01", "2025-12-31"),
    "validation": ("2026-01-01", "2026-06-30"),
    "test": ("2026-07-01", "2026-11-30"),
}

LLM_MODEL_DEFAULT = "claude-haiku-5-5"


def env(name: str, default: str = "") -> str:
    """A setting from the environment (never logged)."""
    return os.environ.get(name, default).strip()


def env_flag(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None or not v.strip():
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def dry_run() -> bool:
    """ALERTS_DRY_RUN defaults to true: print emails instead of sending them."""
    return env_flag("ALERTS_DRY_RUN", True)


def llm_model() -> str:
    return env("ALERTS_LLM_MODEL") or LLM_MODEL_DEFAULT
