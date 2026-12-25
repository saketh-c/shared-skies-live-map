"""Constants and environment settings for Shared Skies Alerts.

Every rule the report quotes (thresholds, radii, cooldowns) lives here so the
training pipeline, the hourly job and the API read the same values. Secrets are
read from the environment only and never printed.
"""
from __future__ import annotations

import os
import sys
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
# Range rule, added to the spec's rules (DIFFERENCES_FROM_SPEC.md): drop an hour if either
# channel's hourly cf_1 is above this. Plantower's PMS5003 manual gives the sensor's maximum
# PM2.5 range as at least 1,000 µg/m³. Some sensors in the history were stuck at thousands of
# µg/m³ with both channels agreeing, which the A/B rule cannot catch.
PA_CF1_MAX = 1000.0            # µg/m³
# A sensor whose hours mostly fail these rules when the air is not clean, added to the spec's rules
# (DIFFERENCES_FROM_SPEC.md, item 4): one of its channels is usually dead or drifting. In clean air a
# channel that reads about 0 is less than AB_ABS_DIFF from the good one, so the A/B rule passes the sensor.
NOT_CLEAN_CF1 = 10.0           # µg/m³: an hour counts as not clean if either channel's cf_1 is this high
NOT_CLEAN_MIN_HOURS = 24       # with fewer such hours a sensor is not judged
NOT_CLEAN_DAYS = 14            # the ZIP index judges the last days of the history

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


TRUE_WORDS = ("1", "true", "yes", "on")
FALSE_WORDS = ("0", "false", "no", "off")
_flags_reported: set[str] = set()


def env_flag(name: str, default: bool) -> bool:
    """A yes-or-no setting from the environment. Only explicit values count, in any letter case
    and with spaces around them ignored: "1", "true", "yes" and "on" mean True; "0", "false", "no"
    and "off" mean False. Anything else gives `default`: unset, empty, and also values such as "t",
    "y", "enabled" or a typo, so a safety flag stays on its safe side when its value is unclear.
    A value that is set but not recognised is reported once on stderr by the variable's name
    (the value itself is never printed)."""
    value = (os.environ.get(name) or "").strip().lower()
    if value in TRUE_WORDS:
        return True
    if value in FALSE_WORDS:
        return False
    if value and name not in _flags_reported:
        _flags_reported.add(name)
        print(f"[alerts] {name} is set, but not to 1, true, yes, on, 0, false, no or off; "
              f"using its default ({'true' if default else 'false'})", file=sys.stderr, flush=True)
    return default


def dry_run() -> bool:
    """ALERTS_DRY_RUN defaults to true: print emails instead of sending them. Only an explicit
    "0", "false", "no" or "off" turns dry run off; unset, empty or any other value (a typo too)
    keeps it on."""
    return env_flag("ALERTS_DRY_RUN", True)


def llm_model() -> str:
    return env("ALERTS_LLM_MODEL") or LLM_MODEL_DEFAULT

# ── Sign-up, API and delivery (spec Phase 4) ─────────────────────────────────
MAX_ZIPS = 3
ZIP_LABELS = ("Home", "School", "Work", "Other")
LANGUAGE_CHOICES = ("en", "es", "both")
LEVEL_CHOICES = ("sensitive", "everyone")     # sensitive: orange and up; everyone: red and up
SIGNUPS_PER_IP_PER_HOUR = 5
# A sign-up still unconfirmed this many days after its last confirmation email is deleted (by the
# next accepted sign-up and by the hourly job). The confirmation email promises it.
UNCONFIRMED_KEEP_DAYS = 7
STATUS_CACHE_S = 300
SENSOR_HOURLY_KEEP_DAYS = 7


def send_to_subscribers() -> bool:
    """ALERTS_SEND_TO_SUBSCRIBERS defaults to false: with dry run off, email goes only to
    ALERTS_TEST_INBOX. Only an explicit "1", "true", "yes" or "on" turns it on; unset, empty or
    any other value (a typo too) keeps it off."""
    return env_flag("ALERTS_SEND_TO_SUBSCRIBERS", False)


def public_base_url() -> str:
    return (env("PUBLIC_BASE_URL") or "http://localhost:5173").rstrip("/")


def api_base_url() -> str:
    """Where confirm and unsubscribe links point (the backend); defaults to PUBLIC_BASE_URL,
    which reaches the backend through the Vercel /api rewrite."""
    return (env("ALERTS_API_BASE_URL") or public_base_url()).rstrip("/")
