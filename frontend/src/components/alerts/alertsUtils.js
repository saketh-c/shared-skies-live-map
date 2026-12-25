/**
 * Pure helpers for the Shared Skies Alerts tab: no React, no DOM, no network,
 * so every rule the tab shows is unit tested (alertsUtils.test.js).
 *
 * The AQI rules match alerts/aqi.py (EPA's 2024 PM2.5 breakpoints, the
 * concentration truncated to 0.1 first) and the chance formatting matches
 * format_chance in alerts/templates.py (5% steps, 5% to 95%, Python's
 * round-half-to-even), so the tab, the emails and the replay always agree.
 */

export const AIRNOW_URL = "https://www.airnow.gov/";
/** NowCast (µg/m³) where orange, Unhealthy for Sensitive Groups, starts (level 1). */
export const ORANGE_NOWCAST = 35.5;
/** The distance note is added when the closest sensor is more than this far away. */
export const DISTANCE_NOTE_KM = 2.0;
/**
 * The hourly job rewrites every ZIP's status each hour. A status older than
 * this means the job has stopped, so the tab shows "No current data" instead
 * of presenting old readings as current.
 */
export const STALE_STATUS_MS = 3 * 60 * 60 * 1000;
export const MAX_SIGNUP_ZIPS = 3;
/** Values the API accepts (alerts/config.py). Display names come from i18n.js. */
export const ZIP_LABELS = Object.freeze(["Home", "School", "Work", "Other"]);
export const LANGUAGE_CHOICES = Object.freeze(["en", "es", "both"]);
export const LEVEL_CHOICES = Object.freeze(["sensitive", "everyone"]);
/** Replay ids the API serves (no path traversal). */
export const EVENT_ID_RE = /^[A-Za-z0-9_-]{1,80}$/;

/**
 * EPA 2024 PM2.5 breakpoints (EPA-454/B-24-002) with the official AQI colors.
 * Keys match alerts/aqi.py CATEGORY_KEYS.
 */
export const AQI_CATEGORIES = Object.freeze([
  { key: "good", cLo: 0.0, cHi: 9.0, iLo: 0, iHi: 50, color: "#00E400" },
  { key: "moderate", cLo: 9.1, cHi: 35.4, iLo: 51, iHi: 100, color: "#FFFF00" },
  { key: "usg", cLo: 35.5, cHi: 55.4, iLo: 101, iHi: 150, color: "#FF7E00" },
  { key: "unhealthy", cLo: 55.5, cHi: 125.4, iLo: 151, iHi: 200, color: "#FF0000" },
  { key: "very_unhealthy", cLo: 125.5, cHi: 225.4, iLo: 201, iHi: 300, color: "#8F3F97" },
  { key: "hazardous", cLo: 225.5, cHi: 325.4, iLo: 301, iHi: 500, color: "#7E0023" },
].map((c) => Object.freeze(c)));

/** Alert levels and their official AQI colors (purple is sent as a level 2 alert). */
export const ALERT_LEVEL_COLORS = Object.freeze({ orange: "#FF7E00", red: "#FF0000", purple: "#8F3F97" });
const ALERT_LEVEL_RANK = { purple: 0, red: 1, orange: 2 };
const ALERT_KINDS = ["forecast", "sensor_first"];
const REPLAY_REASONS = ["forecast", "sensor_first_here", "sensor_first_nearby"];

export const isFiniteNumber = (v) => typeof v === "number" && Number.isFinite(v);
const str = (v) => (typeof v === "string" && v.trim() ? v : null);

// ── AQI ─────────────────────────────────────────────────────────────────────

/**
 * Truncate to 0.1 µg/m³, as EPA does for PM2.5. Rounds to 6 decimals first so
 * a value stored as 28.399999999 is not cut to 28.3 (same as aqi.truncate1).
 */
export function truncate1(x) {
  return Math.floor(Math.round(x * 10 * 1e6) / 1e6) / 10;
}

function band(nowcast) {
  const c = truncate1(Math.max(nowcast, 0));
  const row = AQI_CATEGORIES.find((b) => c <= b.cHi) ?? AQI_CATEGORIES[AQI_CATEGORIES.length - 1];
  return { c, row };
}

/** The AQI category ({key, color, ...}) for a NowCast in µg/m³, or null. */
export function aqiCategory(nowcast) {
  return isFiniteNumber(nowcast) ? band(nowcast).row : null;
}

/**
 * The AQI number for a NowCast in µg/m³, rounded half up; null when missing.
 * Above 325.4 the Hazardous slope is extended, like aqi.aqi in Python.
 */
export function aqiFromNowcast(nowcast) {
  if (!isFiniteNumber(nowcast)) return null;
  const { c, row } = band(nowcast);
  return Math.floor(((row.iHi - row.iLo) / (row.cHi - row.cLo)) * (c - row.cLo) + row.iLo + 0.5);
}

export function categoryByKey(key) {
  return AQI_CATEGORIES.find((c) => c.key === key) ?? null;
}

/** The server's category when it sends a known key, else the one its NowCast implies. */
export function resolveCategory(key, nowcast) {
  return categoryByKey(key) ?? aqiCategory(nowcast);
}

// ── Chances ─────────────────────────────────────────────────────────────────

/** Python's round(): halves go to the even neighbour (round(2.5) == 2). */
export function roundHalfEven(x) {
  const lo = Math.floor(x);
  const diff = x - lo;
  if (diff > 0.5) return lo + 1;
  if (diff < 0.5) return lo;
  return lo % 2 === 0 ? lo : lo + 1;
}

/**
 * A calibrated probability as a percentage in 5% steps, clamped to 5..95 like
 * templates.format_chance. `bound` says when the clamp changed the value
 * ("low": under 5%, "high": over 95%), so the tab can say "Less than 5%"
 * instead of overstating a tiny chance. Null for a missing probability.
 */
export function chancePercent(p) {
  if (!isFiniteNumber(p)) return null;
  const raw = 5 * roundHalfEven((100 * p) / 5);
  const pct = Math.min(95, Math.max(5, raw));
  return { pct, bound: raw < 5 ? "low" : raw > 95 ? "high" : null };
}

/** "35%", exactly as the emails print a chance; null for a missing probability. */
export function formatChance(p) {
  const c = chancePercent(p);
  return c ? `${c.pct}%` : null;
}

/** A probability as a whole percentage (the replay compares it with the threshold). */
export function wholePercent(p) {
  return isFiniteNumber(p) ? Math.round(Math.min(1, Math.max(0, p)) * 100) : null;
}

// ── ZIP codes ───────────────────────────────────────────────────────────────

/**
 * Reads a typed ZIP code: five digits, optionally followed by a ZIP+4 suffix.
 * Returns {zip, error} with error "empty" or "format".
 */
export function parseZipInput(raw) {
  const s = String(raw ?? "").trim();
  if (!s) return { zip: null, error: "empty" };
  const m = /^(\d{5})(?:[-\s]?\d{4})?$/.exec(s);
  return m ? { zip: m[1], error: null } : { zip: null, error: "format" };
}

/** The zip_index.json entry for a ZIP code, or null. */
export function zipEntry(index, zip) {
  const zips = index?.zips;
  if (!zips || typeof zip !== "string" || !Object.prototype.hasOwnProperty.call(zips, zip)) return null;
  return zips[zip];
}

/**
 * Validates a typed ZIP code against the bundled index of Dallas County ZIP
 * codes. Returns {ok, zip, error} with error "empty", "format" or "unknown".
 */
export function validateZip(raw, index) {
  const { zip, error } = parseZipInput(raw);
  if (error) return { ok: false, zip: null, error };
  if (!zipEntry(index, zip)) return { ok: false, zip, error: "unknown" };
  return { ok: true, zip, error: null };
}

/** A neighborhood name we are sure of ("West Dallas"), or null for a plain ZIP code. */
export function zipName(entry, lang) {
  if (!entry || entry.named !== true) return null;
  return str(lang === "es" ? entry.label_es : entry.label) ?? str(entry.label);
}

/**
 * The place as it reads inside a sentence, like the emails: "West Dallas
 * (75212)", "ZIP 75216" or, in Spanish, "el código postal 75216".
 */
export function placeInSentence(entry, zip, lang) {
  const name = zipName(entry, lang);
  if (name) return `${name} (${zip})`;
  if (lang === "es") return str(entry?.label_es) ?? `el código postal ${zip}`;
  return str(entry?.label) ?? `ZIP ${zip}`;
}

/** A distance in kilometres as whole miles, at least 1, like templates.format_miles. */
export function formatMiles(km) {
  return String(Math.max(1, Math.floor(Number(km) / 1.609344 + 0.5)));
}

/**
 * Kilometres for the distance note ("The closest sensor is about N miles away"),
 * or null when the ZIP has a sensor inside it or within 1.5 km, or the
 * closest one is no more than 2 km away.
 */
export function distanceNoteKm(entry, payload) {
  if (entry?.distance_note === true && isFiniteNumber(entry?.nearest?.km)) return entry.nearest.km;
  if (payload?.uses_nearest === true && isFiniteNumber(payload?.nearest_km) && payload.nearest_km > DISTANCE_NOTE_KM) {
    return payload.nearest_km;
  }
  return null;
}

const validBbox = (b) => Array.isArray(b) && b.length === 4 && b.every(isFiniteNumber);

/**
 * The sensors a ZIP code uses, with coordinates: those inside it or within
 * 1.5 km ("sensors"), or the closest one when it has none ("uses_nearest").
 */
export function zipMapSensors(index, zip) {
  const entry = zipEntry(index, zip);
  if (!entry) return [];
  const own = Array.isArray(entry.sensors) ? entry.sensors : [];
  const ids = entry.uses_nearest === true || own.length === 0 ? [entry.nearest?.sensor_index] : own;
  const out = [];
  const seen = new Set();
  for (const id of ids) {
    if (id == null || seen.has(String(id))) continue;
    const s = index?.sensors?.[String(id)];
    if (s && isFiniteNumber(s.lat) && isFiniteNumber(s.lon)) {
      seen.add(String(id));
      out.push({ id, lat: s.lat, lon: s.lon });
    }
  }
  return out;
}

/**
 * What the map needs to highlight a ZIP's sensors: {zip, sensors: [{id, lat,
 * lon}], bbox: [latMin, lonMin, latMax, lonMax], usesNearest, nearestKm,
 * nearestMilesText, place: {en, es}}. Everything is ready to print, so the map
 * (in the main bundle) never imports this module. Null for an unknown ZIP.
 */
export function zipHighlight(index, zip) {
  const entry = zipEntry(index, zip);
  if (!entry) return null;
  const km = isFiniteNumber(entry.nearest?.km) ? entry.nearest.km : null;
  return {
    zip,
    sensors: zipMapSensors(index, zip),
    bbox: validBbox(entry.bbox) ? [...entry.bbox] : null,
    usesNearest: entry.uses_nearest === true,
    nearestKm: km,
    nearestMilesText: km == null ? null : formatMiles(km),
    place: { en: placeInSentence(entry, zip, "en"), es: placeInSentence(entry, zip, "es") },
  };
}

// ── Status (GET /api/alerts/status) ─────────────────────────────────────────

/** Checks the status response's shape: {updatedAt, zips: {zip: payload}}, or null. */
export function normalizeStatus(json) {
  if (!json || typeof json !== "object" || Array.isArray(json)) return null;
  const zips = {};
  if (json.zips && typeof json.zips === "object") {
    for (const [zip, payload] of Object.entries(json.zips)) {
      if (/^\d{5}$/.test(zip) && payload && typeof payload === "object") zips[zip] = payload;
    }
  }
  return { updatedAt: str(json.updated_at), zips };
}

/** The first ISO time among the arguments that parses, or null. */
export function firstValidIso(...values) {
  for (const v of values) {
    if (typeof v === "string" && !Number.isNaN(Date.parse(v))) return v;
  }
  return null;
}

/** True when a status time is missing or older than STALE_STATUS_MS. */
export function isStale(iso, nowMs = Date.now(), maxAgeMs = STALE_STATUS_MS) {
  const ts = typeof iso === "string" ? Date.parse(iso) : NaN;
  if (Number.isNaN(ts)) return true;
  return nowMs - ts > maxAgeMs;
}

/** An active alert from a payload, {level, kind, since}, or null. */
export function normalizeActiveAlert(a) {
  if (!a || typeof a !== "object" || !Object.prototype.hasOwnProperty.call(ALERT_LEVEL_RANK, a.level)) return null;
  return {
    level: a.level,
    kind: ALERT_KINDS.includes(a.kind) ? a.kind : null,
    since: firstValidIso(a.since_utc),
  };
}

/**
 * Everything the status card shows for one ZIP code. `kind` is "ok" or
 * "no_data"; `reason` says why there is no data: "missing" (the ZIP is not in
 * the status), "no_data" (no fresh sensor) or "stale" (the hourly job has not
 * updated it lately). The distance note comes from the bundled index, so it is
 * shown even when there is no data.
 */
export function statusView(payload, entry, nowMs = Date.now(), fallbackUpdatedAt = null) {
  const p = payload && typeof payload === "object" ? payload : null;
  const updatedAt = firstValidIso(p?.updated_at, p?.last_update_utc, fallbackUpdatedAt);
  const stale = p != null && isStale(updatedAt, nowMs);
  const base = {
    updatedAt,
    distanceKm: distanceNoteKm(entry, p),
    activeAlert: p && !stale ? normalizeActiveAlert(p.active_alert) : null,
  };
  const noData = (reason) => ({ ...base, kind: "no_data", reason });
  if (!p) return noData("missing");
  if (stale) return noData("stale");
  if (p.status !== "ok") return noData("no_data");
  const nowcast = isFiniteNumber(p.nowcast) ? p.nowcast : null;
  const category = resolveCategory(p.category, nowcast);
  if (nowcast == null || !category) return noData("no_data");
  const sensors = (Array.isArray(p.sensors) ? p.sensors : [])
    .filter((s) => s && typeof s === "object" && s.sensor_index != null)
    .map((s) => ({
      id: s.sensor_index,
      nowcast: isFiniteNumber(s.nowcast) ? s.nowcast : null,
      fresh: s.fresh === true,
    }));
  return {
    ...base,
    kind: "ok",
    reason: null,
    nowcast,
    category,
    aqi: isFiniteNumber(p.aqi) ? Math.round(p.aqi) : aqiFromNowcast(nowcast),
    chance: chancePercent(p.prob_orange_3h),
    sensors,
    freshSensors: sensors.filter((s) => s.fresh && s.nowcast != null).length,
  };
}

/** ZIP codes with an active, current alert: most severe first, then by ZIP. */
export function activeAlerts(status, index, nowMs = Date.now()) {
  const out = [];
  for (const [zip, payload] of Object.entries(status?.zips ?? {})) {
    const alert = normalizeActiveAlert(payload?.active_alert);
    if (!alert) continue;
    if (isStale(firstValidIso(payload.updated_at, payload.last_update_utc, status.updatedAt), nowMs)) continue;
    out.push({ zip, ...alert, entry: zipEntry(index, zip) });
  }
  return out.sort((a, b) => ALERT_LEVEL_RANK[a.level] - ALERT_LEVEL_RANK[b.level] || a.zip.localeCompare(b.zip));
}

/**
 * Which "Updated ..." string to show, with the same steps as the map's
 * sidebar: {key: "updated_just_now"}, {key: "updated_minutes_ago", n} under
 * two hours, else {key: "updated_hours_ago", n}. Null for a bad time.
 */
export function updatedAgo(iso, nowMs = Date.now()) {
  const ts = typeof iso === "string" ? Date.parse(iso) : NaN;
  if (Number.isNaN(ts)) return null;
  // A client clock behind the server would otherwise go negative.
  const min = Math.max(0, Math.floor((nowMs - ts) / 60000));
  if (min < 1) return { key: "updated_just_now" };
  return min < 120 ? { key: "updated_minutes_ago", n: min } : { key: "updated_hours_ago", n: Math.floor(min / 60) };
}

// ── URL (deep links into the tab) ───────────────────────────────────────────

/**
 * Reads the Alerts tab's URL parameters: ?tab=alerts (optionally &zip=75212)
 * or ?replay=<event_id>. The replay id is returned as given; AlertReplay
 * checks it before fetching.
 */
export function readAlertsParams(search) {
  const p = new URLSearchParams(search || "");
  const replay = p.get("replay") || null;
  return { open: p.get("tab") === "alerts" || replay != null, zip: p.get("zip") || null, replay };
}

/**
 * The query string for the tab's state, keeping every other parameter:
 * "?tab=alerts&zip=75212", "?replay=<id>", or, once the tab is closed, the
 * original query without the Alerts parameters. A link's lang goes too: it has
 * done its work by then, and would undo a later choice of language on reload.
 */
export function alertsSearch(search, { open, zip = null, replay = null }) {
  const p = new URLSearchParams(search || "");
  if (open || p.get("tab") === "alerts") p.delete("tab");
  p.delete("zip");
  p.delete("replay");
  p.delete("lang");
  if (open) {
    if (replay) {
      p.set("replay", replay);
    } else {
      p.set("tab", "alerts");
      if (zip) p.set("zip", zip);
    }
  }
  const s = p.toString();
  return s ? `?${s}` : "";
}

// ── Sign-up ─────────────────────────────────────────────────────────────────

// The pattern alerts/api.py accepts (the WHATWG syntax of <input type="email">,
// with a dot required in the domain), so the form never sends an address the
// API would reject after a slow wake-up.
const EMAIL_RE = /^[A-Za-z0-9.!#$%&'*+\/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$/;

/** The same syntax check as the server (alerts/api.py valid_email): 3 to 254 characters. */
export function validEmail(email) {
  const e = String(email ?? "").trim();
  return e.length >= 3 && e.length <= 254 && EMAIL_RE.test(e);
}

/**
 * Checks the sign-up form and builds the POST /api/alerts/subscribe body.
 * `form` = {email, rows: [{zip, label}], language, level, isAdult, website}.
 * Empty ZIP rows are skipped; at least one ZIP is required. Returns {ok,
 * errors: {email, zips: [per row], zipsGeneral, isAdult}, payload}. Error
 * codes: "invalid_email"; per row "format", "unknown" or "duplicate";
 * "zip_needed"; "must_be_adult".
 */
export function validateSignup(form, index) {
  const errors = { email: null, zips: [], zipsGeneral: null, isAdult: null };
  const email = String(form?.email ?? "").trim();
  if (!validEmail(email)) errors.email = "invalid_email";
  const rows = Array.isArray(form?.rows) ? form.rows.slice(0, MAX_SIGNUP_ZIPS) : [];
  const zips = [];
  const seen = new Set();
  rows.forEach((row, i) => {
    errors.zips[i] = null;
    const raw = String(row?.zip ?? "").trim();
    if (!raw) return;
    const v = validateZip(raw, index);
    if (!v.ok) {
      errors.zips[i] = v.error;
    } else if (seen.has(v.zip)) {
      errors.zips[i] = "duplicate";
    } else {
      seen.add(v.zip);
      zips.push({ zip: v.zip, label: ZIP_LABELS.includes(row.label) ? row.label : null });
    }
  });
  if (zips.length === 0 && !errors.zips.some(Boolean)) errors.zipsGeneral = "zip_needed";
  if (form?.isAdult !== true) errors.isAdult = "must_be_adult";
  const ok = !errors.email && !errors.zips.some(Boolean) && !errors.zipsGeneral && !errors.isAdult;
  const payload = ok
    ? {
        email,
        zips,
        language: LANGUAGE_CHOICES.includes(form.language) ? form.language : "both",
        level: LEVEL_CHOICES.includes(form.level) ? form.level : "sensitive",
        is_adult: true,
        website: String(form.website ?? ""),
      }
    : null;
  return { ok, errors, payload };
}

const SIGNUP_ERROR_CODES = ["invalid_email", "invalid_zips", "must_be_adult", "rate_limited", "not_configured"];

/**
 * Maps a failed sign-up response to a message code. `status` is the HTTP
 * status (0 when the request never got an answer) and `body` the parsed JSON
 * or null. Gateway errors and timeouts mean the server is asleep or waking.
 */
export function signupErrorCode(status, body) {
  const detail = body && typeof body === "object" ? body.detail : null;
  if (typeof detail === "string" && SIGNUP_ERROR_CODES.includes(detail)) return detail;
  if (status === 429) return "rate_limited";
  if (status === 400 || status === 422) return "invalid_form";
  if (status === 0 || status === 502 || status === 503 || status === 504) return "network";
  return "server";
}

// ── Replay (GET /api/alerts/replay/<id>) ────────────────────────────────────

/** Index of the first hour with an alert, or -1. */
export function firstAlertIndex(hours) {
  return hours.findIndex((h) => h.alert === true);
}

/**
 * Index of the alert the evaluation credits for the event: the hour the file
 * names in first_alert_offset_h (the first alert in the 3 hours before onset)
 * when that hour has an alert, else the first hour with an alert, else -1.
 * The 6-hour cooldown allows an earlier alert inside the 12 hours shown (for
 * example at -9 and again at -3); counting from that one would claim a longer
 * lead time than the report gives for the event.
 */
export function creditedAlertIndex(hours, firstAlertOffsetH) {
  if (isFiniteNumber(firstAlertOffsetH)) {
    const i = hours.findIndex((h) => h.offsetH === firstAlertOffsetH && h.alert === true);
    if (i >= 0) return i;
  }
  return firstAlertIndex(hours);
}

/** Index of the onset hour (offset 0), else of the first orange NowCast, or -1. */
export function onsetIndex(hours) {
  const i = hours.findIndex((h) => h.offsetH === 0);
  return i >= 0 ? i : hours.findIndex((h) => h.nowcast != null && h.nowcast >= ORANGE_NOWCAST);
}

// ── Replay times ────────────────────────────────────────────────────────────
//
// A replay row's time_local and time_utc are the START of the hour whose
// PurpleAir average the row holds. That average exists only once the hour is
// over, so the hourly job sees it (and could send an alert) at the END of the
// hour: run_hourly stamps a live alert since_utc = the hour + 1 h, so the
// live tab says "Since 9 PM" for an alert on the 8 PM hour, and it stamps the
// improving email's time the same way. The replay shows every hour at its
// end too, so its times match the live tab.

const HOUR_MS = 60 * 60 * 1000;
/** Every replay time is Dallas local time (alerts/config.py LOCAL_TZ). */
const REPLAY_TIME_ZONE = "America/Chicago";

const pad2 = (n) => String(n).padStart(2, "0");

/**
 * A wall-clock time ("2026-07-04T21:00") as milliseconds on a clock with no
 * time zone, so adding an hour never depends on the viewer's own zone. NaN
 * for anything else, an impossible date (Feb 30) included.
 */
function wallClockMs(text) {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(String(text ?? ""));
  if (!m) return NaN;
  const [y, mo, d, h, mi] = m.slice(1).map(Number);
  if (h > 23 || mi > 59) return NaN;
  const ms = Date.UTC(y, mo - 1, d, h, mi);
  const back = new Date(ms);
  return back.getUTCFullYear() === y && back.getUTCMonth() === mo - 1 && back.getUTCDate() === d ? ms : NaN;
}

/** The wall-clock text ("2026-07-04T22:00") for milliseconds from wallClockMs. */
function wallClockText(ms) {
  const d = new Date(ms);
  return `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())}T${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}`;
}

/** Milliseconds of a UTC time that names its zone ("2026-07-05T02:00:00Z"), else NaN. */
function utcMs(text) {
  return typeof text === "string" && /(?:Z|[+-]\d{2}:?\d{2})$/i.test(text) ? Date.parse(text) : NaN;
}

/** Dallas wall-clock text at a UTC instant, from the browser's time zone data; null without it. */
function dallasWallClock(ms) {
  try {
    const parts = new Intl.DateTimeFormat("en-US", {
      timeZone: REPLAY_TIME_ZONE,
      hourCycle: "h23",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    }).formatToParts(new Date(ms));
    const get = (type) => parts.find((p) => p.type === type)?.value;
    const text = `${get("year")}-${get("month")}-${get("day")}T${get("hour")}:${get("minute")}`;
    return Number.isNaN(wallClockMs(text)) ? null : text;
  } catch (_) {
    return null;
  }
}

/**
 * The local time ("2026-07-04T22:00") when a replay hour's reading was
 * complete: the end of the hour that its time_local starts. It comes from the
 * file itself where it can: the time_local of the row that starts one hour
 * (in UTC) later, which is right across midnight and both DST changes. With
 * no such row (the last hour of the file), the hour's end in UTC is read in
 * Dallas time, from the browser's time zone data when that data agrees with
 * the file at the hour's start, else with the hour's own UTC offset (its
 * time_local minus its time_utc). Without a usable time_utc, one hour is added
 * to time_local. Null when time_local cannot be read.
 * `nextStartByUtc` maps each row's UTC start (ms) to its time_local.
 */
export function hourEndLocal(timeLocal, timeUtc, nextStartByUtc = new Map()) {
  const startWall = wallClockMs(timeLocal);
  if (Number.isNaN(startWall)) return null;
  const startUtc = utcMs(timeUtc);
  if (Number.isNaN(startUtc)) return wallClockText(startWall + HOUR_MS);
  const endUtc = startUtc + HOUR_MS;
  const next = nextStartByUtc.get(endUtc);
  if (next != null) return next;
  if (dallasWallClock(startUtc) === wallClockText(startWall)) {
    const end = dallasWallClock(endUtc);
    if (end) return end;
  }
  return wallClockText(endUtc + (startWall - startUtc));
}

/**
 * Adds endLocal (hourEndLocal) to every normalized replay hour, using the
 * other rows of the same file.
 */
function withHourEnds(hours) {
  const startByUtc = new Map();
  for (const h of hours) {
    const u = utcMs(h.timeUtc);
    if (!Number.isNaN(u) && !Number.isNaN(wallClockMs(h.timeLocal))) startByUtc.set(u, h.timeLocal.slice(0, 16));
  }
  return hours.map((h) => ({ ...h, endLocal: hourEndLocal(h.timeLocal, h.timeUtc, startByUtc) }));
}

/**
 * Checks a replay file and puts it in the shape the player draws: hours
 * sorted by offset, numbers or null, each hour's AQI category resolved,
 * probabilities clamped to 0..1, each hour's end in local time (endLocal,
 * the time the player shows), plus the indexes of the event's credited alert
 * (creditedAlertIndex) and of onset. Null when the file has fewer than two
 * usable hours.
 */
export function normalizeReplay(json) {
  if (!json || typeof json !== "object" || !Array.isArray(json.hours)) return null;
  const rows = json.hours
    .filter((h) => h && typeof h === "object" && isFiniteNumber(h.offset_h))
    .map((h) => {
      const nowcast = isFiniteNumber(h.nowcast) ? h.nowcast : null;
      const alert = h.alert === true;
      return {
        offsetH: h.offset_h,
        timeLocal: str(h.time_local),
        timeUtc: str(h.time_utc),
        nowcast,
        aqi: nowcast == null ? null : isFiniteNumber(h.aqi) ? Math.round(h.aqi) : aqiFromNowcast(nowcast),
        category: nowcast == null ? null : resolveCategory(h.category, nowcast),
        prob: isFiniteNumber(h.prob) ? Math.min(1, Math.max(0, h.prob)) : null,
        alert,
        reason: alert && REPLAY_REASONS.includes(h.reason) ? h.reason : null,
      };
    })
    .sort((a, b) => a.offsetH - b.offsetH);
  if (rows.length < 2) return null;
  const hours = withHourEnds(rows);
  const threshold = isFiniteNumber(json.threshold) && json.threshold > 0 && json.threshold < 1 ? json.threshold : null;
  const firstAlert = creditedAlertIndex(hours, json.first_alert_offset_h);
  return {
    eventId: str(json.event_id),
    title: str(json.title),
    titleEs: str(json.title_es),
    place: str(json.place),
    placeEs: str(json.place_es),
    zip: str(json.zip),
    sensorIndex: json.sensor_index ?? null,
    onsetLocal: str(json.onset_local),
    onsetUtc: str(json.onset_utc),
    threshold,
    firstAlertReason: REPLAY_REASONS.includes(json.first_alert_reason) ? json.first_alert_reason : null,
    hours,
    firstAlert,
    onset: onsetIndex(hours),
  };
}

/** Hours from the credited alert to onset (positive: the alert came first), or null. */
export function leadHours(replay) {
  if (!replay || replay.firstAlert < 0 || replay.onset < 0) return null;
  return replay.hours[replay.onset].offsetH - replay.hours[replay.firstAlert].offsetH;
}

/** A frame index kept inside 0..n-1 (0 for anything unusable). */
export function clampIndex(i, n) {
  if (!(n > 0)) return 0;
  const k = Math.round(Number(i));
  return Number.isFinite(k) ? Math.min(n - 1, Math.max(0, k)) : 0;
}

/**
 * The state of the replay at one frame: the hour, whether an alert has been
 * sent by then, whether one went out this hour (with its reason), and whether
 * the air has turned orange yet. Every hour's own alert flag counts, so the
 * words match the table even when an earlier alert precedes the credited one.
 */
export function replayFrame(replay, index) {
  const i = clampIndex(index, replay.hours.length);
  const hour = replay.hours[i];
  const isAlertHour = hour.alert === true;
  return {
    index: i,
    hour,
    alertSent: replay.hours.slice(0, i + 1).some((h) => h.alert === true),
    isAlertHour,
    reason: isAlertHour ? hour.reason ?? (i === replay.firstAlert ? replay.firstAlertReason : null) : null,
    onsetReached: replay.onset >= 0 && i >= replay.onset,
    isOnsetHour: i === replay.onset,
  };
}

/** The frame whose hour is closest to an offset in hours (for scrubbing). */
export function nearestIndex(hours, offsetH) {
  let best = 0;
  hours.forEach((h, i) => {
    if (Math.abs(h.offsetH - offsetH) < Math.abs(hours[best].offsetH - offsetH)) best = i;
  });
  return best;
}

const joined = (a, b) => b.offsetH - a.offsetH <= 1 + 1e-9;

/**
 * Polylines (in data units: x = offset hours, y = value) for one field,
 * split wherever a value is missing or an hour is absent.
 */
export function lineRuns(hours, field) {
  const runs = [];
  let run = [];
  hours.forEach((h, i) => {
    const v = h[field];
    if (v == null || (run.length > 0 && !joined(hours[i - 1], h))) {
      if (run.length) runs.push(run);
      run = [];
    }
    if (v != null) run.push([h.offsetH, v]);
  });
  if (run.length) runs.push(run);
  return runs;
}

/**
 * The NowCast line split into colored runs: every segment between two hours
 * is cut at its midpoint, the first half in the earlier hour's AQI color and
 * the second half in the later hour's, and same-color pieces are joined. Each
 * run is {key, color, category, points: [[offset, nowcast], ...]}.
 */
export function nowcastColorRuns(hours) {
  const runs = [];
  const push = (from, to, cat) => {
    const last = runs[runs.length - 1];
    const lastPt = last?.points[last.points.length - 1];
    if (last && last.category === cat.key && lastPt[0] === from[0] && lastPt[1] === from[1]) {
      last.points.push(to);
    } else {
      runs.push({ key: `${runs.length}-${cat.key}`, color: cat.color, category: cat.key, points: [from, to] });
    }
  };
  for (let i = 0; i + 1 < hours.length; i++) {
    const a = hours[i];
    const b = hours[i + 1];
    if (a.nowcast == null || b.nowcast == null || !a.category || !b.category || !joined(a, b)) continue;
    const mid = [(a.offsetH + b.offsetH) / 2, (a.nowcast + b.nowcast) / 2];
    push([a.offsetH, a.nowcast], mid, a.category);
    push(mid, [b.offsetH, b.nowcast], b.category);
  }
  return runs;
}

/** Hours with a value but no neighbour to draw a line to (drawn as dots). */
export function isolatedPoints(hours, field) {
  return lineRuns(hours, field).filter((run) => run.length === 1).map((run) => run[0]);
}

/** X-axis ticks for the replay: every `step` hours, including 0 (the onset). */
export function offsetTicks(minOffset, maxOffset, step = 3) {
  const ticks = [];
  if (!isFiniteNumber(minOffset) || !isFiniteNumber(maxOffset) || !(step > 0)) return ticks;
  for (let v = Math.ceil(minOffset / step) * step; v <= maxOffset; v += step) ticks.push(v === 0 ? 0 : v);
  return ticks;
}

/**
 * Places the replay chart's event labels ("Alert sent", "Air turned orange")
 * on two rows above the plot. Each marker line starts at its own label and
 * runs down, so a label must never cross the other event's line: both labels
 * point the same way when they can (to the left of their line if both fit,
 * else to the right), and the event whose line the other label would cross
 * goes on the lower row. `events` = [{key, x, text}] in chart units; returns
 * [{key, x, text, row (0 = top), anchor ("start" | "end"), labelX}].
 * Widths are estimated from the text length (`charW` units per character).
 */
export function layoutEventLabels(events, width, { charW = 5.8, pad = 4 } = {}) {
  const items = (events || []).filter((e) => e && isFiniteNumber(e.x) && typeof e.text === "string");
  const fitsLeft = (e) => e.x - pad - e.text.length * charW >= 0;
  const fitsRight = (e) => e.x + pad + e.text.length * charW <= width;
  let anchors;
  if (items.every(fitsLeft)) anchors = items.map(() => "end");
  else if (items.every(fitsRight)) anchors = items.map(() => "start");
  else anchors = items.map((e) => (fitsLeft(e) ? "end" : "start"));
  const placed = items.map((e, i) => ({
    key: e.key,
    x: e.x,
    text: e.text,
    anchor: anchors[i],
    labelX: anchors[i] === "end" ? e.x - pad : e.x + pad,
    row: 0,
  }));
  if (placed.length === 2) {
    const [a, b] = placed[0].x <= placed[1].x ? placed : [placed[1], placed[0]];
    // Labels pointing left: the right event on top, so the left label (below)
    // ends before the right event's line. Pointing right: the reverse.
    const lower = a.anchor === "end" && b.anchor === "end" ? a : b;
    lower.row = 1;
  } else if (placed.length > 2) {
    placed.forEach((p, i) => { p.row = i; });
  }
  return placed;
}

/** A y axis for the NowCast panel: {max, ticks}, always tall enough for 35.5. */
export function nowcastAxis(hours) {
  const values = hours.map((h) => h.nowcast).filter(isFiniteNumber);
  const top = Math.max(40, ...values) * 1.1;
  const step = top <= 80 ? 20 : top <= 200 ? 50 : 100;
  const max = Math.ceil(top / step) * step;
  const ticks = [];
  for (let v = 0; v <= max; v += step) ticks.push(v);
  return { max, ticks };
}

const MONTHS = {
  en: ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
  es: ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"],
};

/**
 * A Dallas wall-clock time ("2026-07-04T21:00") as "Jul 4, 9 PM" or
 * "4 jul, 9 p. m." (the hour style the emails use). The text is read as
 * written, so the viewer's own time zone never shifts it.
 */
export function formatLocalHour(timeLocal, lang) {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(String(timeLocal ?? ""));
  if (!m) return null;
  const month = Number(m[2]);
  const day = Number(m[3]);
  const hour = Number(m[4]);
  if (month < 1 || month > 12 || day < 1 || day > 31 || hour > 23) return null;
  const h12 = hour % 12 || 12;
  if (lang === "es") return `${day} ${MONTHS.es[month - 1]}, ${h12} ${hour < 12 ? "a. m." : "p. m."}`;
  return `${MONTHS.en[month - 1]} ${day}, ${h12} ${hour < 12 ? "AM" : "PM"}`;
}

/**
 * The time the replay shows for an hour: when that hour's reading was
 * complete (its endLocal from normalizeReplay), as "Jul 4, 10 PM" for the
 * 9 PM hour; its offset from onset ("-2 h") when the file gives no time.
 * The readout, the slider, the events list and the table all use it.
 */
export function replayHourTime(hour, lang) {
  return formatLocalHour(hour?.endLocal, lang) ?? offsetLabel(hour?.offsetH ?? 0);
}

/** "#FF7E00" -> "rgba(255, 126, 0, 0.45)" (the replay dot's glow); null for other input. */
export function hexToRgba(hex, alpha) {
  const m = /^#([0-9a-f]{6})$/i.exec(String(hex ?? ""));
  if (!m) return null;
  const n = parseInt(m[1], 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

/** Axis label for an offset from onset: "-12 h", "0", "+3 h". */
export function offsetLabel(offsetH) {
  if (offsetH === 0) return "0";
  return offsetH > 0 ? `+${offsetH} h` : `${offsetH} h`;
}
