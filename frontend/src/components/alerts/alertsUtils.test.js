import { describe, expect, it, vi } from "vitest";
import { t } from "../../i18n.js";
import zipIndex from "../../data/alerts_zip_index.json";
import replaySample from "./__fixtures__/replay_sample.json";
import replayDstFall from "./__fixtures__/replay_dst_fall.json";
import {
  AIRNOW_URL,
  AQI_CATEGORIES,
  ALERT_LEVEL_COLORS,
  activeAlerts,
  alertsSearch,
  aqiCategory,
  aqiFromNowcast,
  chancePercent,
  clampIndex,
  distanceNoteKm,
  formatChance,
  formatMiles,
  formatLocalHour,
  hexToRgba,
  hourEndLocal,
  isStale,
  isolatedPoints,
  layoutEventLabels,
  leadHours,
  lineRuns,
  nearestIndex,
  normalizeActiveAlert,
  normalizeReplay,
  normalizeStatus,
  nowcastAxis,
  nowcastColorRuns,
  offsetLabel,
  offsetTicks,
  parseZipInput,
  placeInSentence,
  readAlertsParams,
  replayFrame,
  replayHourTime,
  resolveCategory,
  roundHalfEven,
  signupErrorCode,
  statusView,
  truncate1,
  updatedAgo,
  validEmail,
  validateSignup,
  validateZip,
  wholePercent,
  zipEntry,
  zipHighlight,
  zipMapSensors,
  zipName,
} from "./alertsUtils.js";

const EM_DASH = "\u2014";
const NOW = Date.parse("2026-12-21T04:20:00Z");
const minutesBefore = (min) => new Date(NOW - min * 60000).toISOString();

describe("AQI from a NowCast (EPA 2024 breakpoints, same as alerts/aqi.py)", () => {
  it.each([
    [28.4, 87], [9.0, 50], [9.1, 51], [35.5, 101], [55.5, 151], // the spec's hand-checked values
    [0, 0], [35.4, 100], [55.4, 150], [125.4, 200], [125.5, 201],
    [225.4, 300], [225.5, 301], [325.4, 500],
  ])("NowCast %f -> AQI %i", (nc, expected) => {
    expect(aqiFromNowcast(nc)).toBe(expected);
  });

  it("truncates to 0.1 first instead of rounding", () => {
    expect(truncate1(28.399999999)).toBe(28.4);
    expect(truncate1(35.49)).toBe(35.4);
    expect(aqiFromNowcast(9.09)).toBe(50);
    expect(aqiFromNowcast(35.49)).toBe(100);
    expect(aqiCategory(35.49).key).toBe("moderate");
    expect(aqiCategory(9.05).key).toBe("good");
  });

  it.each([
    [-3, "good"], [9.0, "good"], [9.1, "moderate"], [35.4, "moderate"], [35.5, "usg"],
    [55.4, "usg"], [55.5, "unhealthy"], [125.4, "unhealthy"], [125.5, "very_unhealthy"],
    [225.4, "very_unhealthy"], [225.5, "hazardous"], [600, "hazardous"],
  ])("NowCast %f is %s", (nc, key) => {
    expect(aqiCategory(nc).key).toBe(key);
  });

  it("uses the official AQI colors", () => {
    expect(AQI_CATEGORIES.map((c) => [c.key, c.color])).toEqual([
      ["good", "#00E400"], ["moderate", "#FFFF00"], ["usg", "#FF7E00"],
      ["unhealthy", "#FF0000"], ["very_unhealthy", "#8F3F97"], ["hazardous", "#7E0023"],
    ]);
    expect(ALERT_LEVEL_COLORS).toEqual({ orange: "#FF7E00", red: "#FF0000", purple: "#8F3F97" });
  });

  it("returns null for a missing NowCast", () => {
    for (const v of [null, undefined, NaN, Infinity, "35"]) {
      expect(aqiFromNowcast(v)).toBeNull();
      expect(aqiCategory(v)).toBeNull();
    }
  });

  it("agrees with the Python implementation on every hour of the fixture", () => {
    const hours = replaySample.hours.filter((h) => h.nowcast != null);
    expect(hours.length).toBeGreaterThan(10);
    for (const h of hours) {
      expect(aqiFromNowcast(h.nowcast)).toBe(h.aqi);
      expect(aqiCategory(h.nowcast).key).toBe(h.category);
      expect(aqiCategory(h.nowcast).color).toBe(h.color);
    }
  });

  it("prefers the server's category key and falls back to the NowCast", () => {
    expect(resolveCategory("usg", 12).key).toBe("usg");
    expect(resolveCategory("not-a-key", 12).key).toBe("moderate");
    expect(resolveCategory(null, null)).toBeNull();
  });
});

describe("chance of orange (same as templates.format_chance)", () => {
  // Expected strings printed by alerts/templates.py format_chance.
  it.each([
    [0, "5%"], [0.01, "5%"], [0.024, "5%"], [0.025, "5%"], [0.026, "5%"], [0.07, "5%"],
    [0.075, "10%"], [0.125, "10%"], [0.175, "20%"], [0.225, "20%"], [0.31, "30%"],
    [0.33, "35%"], [0.44, "45%"], [0.5, "50%"], [0.625, "60%"], [0.875, "90%"],
    [0.925, "90%"], [0.95, "95%"], [0.975, "95%"], [0.99, "95%"], [1, "95%"],
  ])("p = %f -> %s", (p, expected) => {
    expect(formatChance(p)).toBe(expected);
  });

  it("rounds halves to even, like Python", () => {
    expect([0.5, 1.5, 2.5, 3.5, 4.5].map(roundHalfEven)).toEqual([0, 2, 2, 4, 4]);
    expect(roundHalfEven(2.4999999999999996)).toBe(2);
    expect(roundHalfEven(2.6)).toBe(3);
  });

  it("says when the 5% to 95% clamp changed the value", () => {
    expect(chancePercent(0.01)).toEqual({ pct: 5, bound: "low" });
    expect(chancePercent(0.025)).toEqual({ pct: 5, bound: "low" });
    expect(chancePercent(0.03)).toEqual({ pct: 5, bound: null });
    expect(chancePercent(0.44)).toEqual({ pct: 45, bound: null });
    expect(chancePercent(0.95)).toEqual({ pct: 95, bound: null });
    expect(chancePercent(0.99)).toEqual({ pct: 95, bound: "high" });
    expect(chancePercent(null)).toBeNull();
    expect(formatChance(undefined)).toBeNull();
  });

  it("gives whole percentages for the replay", () => {
    expect(wholePercent(0.31)).toBe(31);
    expect(wholePercent(0.444)).toBe(44);
    expect(wholePercent(1.4)).toBe(100);
    expect(wholePercent(null)).toBeNull();
  });
});

describe("ZIP codes (bundled zip_index.json)", () => {
  it("reads five digits, with or without a ZIP+4 suffix", () => {
    expect(parseZipInput("75212")).toEqual({ zip: "75212", error: null });
    expect(parseZipInput(" 75212 ")).toEqual({ zip: "75212", error: null });
    expect(parseZipInput("75212-1234")).toEqual({ zip: "75212", error: null });
    expect(parseZipInput("75212 1234").zip).toBe("75212");
    expect(parseZipInput("")).toEqual({ zip: null, error: "empty" });
    expect(parseZipInput(null).error).toBe("empty");
    for (const bad of ["7521", "752123", "abcde", "75 212", "75212-12"]) {
      expect(parseZipInput(bad).error).toBe("format");
    }
  });

  it("accepts Dallas County ZIP codes and rejects others", () => {
    expect(Object.keys(zipIndex.zips)).toHaveLength(95);
    expect(validateZip("75212", zipIndex)).toEqual({ ok: true, zip: "75212", error: null });
    expect(validateZip("75216", zipIndex).ok).toBe(true);
    expect(validateZip("76102", zipIndex)).toEqual({ ok: false, zip: "76102", error: "unknown" }); // Fort Worth
    expect(validateZip("75999", zipIndex).error).toBe("unknown");
    expect(validateZip("75", zipIndex).error).toBe("format");
    expect(zipEntry(zipIndex, "__proto__")).toBeNull();
    expect(zipEntry(null, "75212")).toBeNull();
  });

  it("names a ZIP only when the index is sure of the name", () => {
    const wd = zipEntry(zipIndex, "75212");
    const plain = zipEntry(zipIndex, "75216");
    expect(zipName(wd, "en")).toBe("West Dallas");
    expect(zipName(plain, "en")).toBeNull();
    expect(placeInSentence(wd, "75212", "en")).toBe("West Dallas (75212)");
    expect(placeInSentence(plain, "75216", "en")).toBe("ZIP 75216");
    expect(placeInSentence(plain, "75216", "es")).toBe("el código postal 75216");
  });

  // A ZIP with a sensor inside it or within 1.5 km (which ZIPs have one depends on the index build).
  const ownSensors = () => Object.entries(zipIndex.zips).find(([, e]) => !e.uses_nearest);

  it("gives the distance note only when the closest sensor is more than 2 km away", () => {
    expect(distanceNoteKm(zipEntry(zipIndex, "75212"), null)).toBe(7.93);
    expect(ownSensors()).toBeTruthy();
    expect(distanceNoteKm(ownSensors()[1], null)).toBeNull();
    expect(distanceNoteKm(null, { uses_nearest: true, nearest_km: 3.2 })).toBe(3.2);
    expect(distanceNoteKm(null, { uses_nearest: true, nearest_km: 1.9 })).toBeNull();
    for (const [entry] of Object.entries(zipIndex.zips).map(([, e]) => [e])) {
      const km = distanceNoteKm(entry, null);
      expect(km == null || km > 2).toBe(true);
    }
  });

  it("gives kilometres as whole miles like templates.format_miles", () => {
    expect([7.93, 2.01, 0.3, 2.41, 2.42, 26.57, 16.09344].map(formatMiles)).toEqual(["5", "1", "1", "1", "2", "17", "10"]);
  });

  it("maps a ZIP to its own sensors, or to the closest one", () => {
    const wd = zipEntry(zipIndex, "75212");
    expect(zipMapSensors(zipIndex, "75212")).toEqual([{
      id: wd.nearest.sensor_index,
      lat: zipIndex.sensors[String(wd.nearest.sensor_index)].lat,
      lon: zipIndex.sensors[String(wd.nearest.sensor_index)].lon,
    }]);
    const [ownZip, ownEntry] = ownSensors();
    expect(zipMapSensors(zipIndex, ownZip).map((s) => s.id)).toEqual(ownEntry.sensors);
    const multi = Object.entries(zipIndex.zips).find(([, e]) => !e.uses_nearest && e.sensors.length > 1);
    expect(multi).toBeTruthy();
    expect(zipMapSensors(zipIndex, multi[0]).map((s) => s.id)).toEqual(multi[1].sensors);
    expect(zipMapSensors(zipIndex, "99999")).toEqual([]);
  });

  it("can show at least one sensor for every ZIP in the index", () => {
    for (const zip of Object.keys(zipIndex.zips)) {
      const sensors = zipMapSensors(zipIndex, zip);
      expect(sensors.length, zip).toBeGreaterThan(0);
      for (const s of sensors) {
        expect(Number.isFinite(s.lat) && Number.isFinite(s.lon)).toBe(true);
      }
    }
  });

  it("builds the map highlight for a ZIP", () => {
    const h = zipHighlight(zipIndex, "75212");
    expect(h.zip).toBe("75212");
    expect(h.bbox).toEqual(zipEntry(zipIndex, "75212").bbox);
    expect(h.usesNearest).toBe(true);
    expect(h.nearestKm).toBe(7.93);
    expect(h.nearestMilesText).toBe("5"); // printed by the map, which does not import this module
    expect(h.place).toEqual({ en: "West Dallas (75212)", es: "West Dallas (75212)" });
    expect(h.sensors).toHaveLength(1);
    expect(zipHighlight(zipIndex, "00000")).toBeNull();
  });
});

describe("status payloads (GET /api/alerts/status)", () => {
  const ok = {
    zip: "75212", label: "West Dallas", label_es: "West Dallas", status: "ok",
    nowcast: 18.2, aqi: 68, category: "moderate", category_name: "Moderate", color: "#FFFF00",
    prob_orange_3h: 0.07,
    sensors: [
      { sensor_index: 280474, nowcast: 18.2, prob: 0.07, fresh: true, last_hour_utc: "2026-12-21T03:00:00Z" },
      { sensor_index: 111, nowcast: null, prob: null, fresh: false, last_hour_utc: "2026-12-20T20:00:00Z" },
    ],
    uses_nearest: true, nearest_km: 7.93, last_update_utc: "2026-12-21T03:00:00Z",
    active_alert: null, updated_at: minutesBefore(13),
  };
  const wd = zipEntry(zipIndex, "75212");

  it("checks the response shape", () => {
    expect(normalizeStatus(null)).toBeNull();
    expect(normalizeStatus([])).toBeNull();
    expect(normalizeStatus({})).toEqual({ updatedAt: null, zips: {} });
    const s = normalizeStatus({ updated_at: "2026-12-21T04:07:31Z", zips: { 75212: ok, junk: ok, 75216: null } });
    expect(Object.keys(s.zips)).toEqual(["75212"]);
    expect(s.updatedAt).toBe("2026-12-21T04:07:31Z");
  });

  it("shows a current reading", () => {
    const v = statusView(ok, wd, NOW);
    expect(v.kind).toBe("ok");
    expect(v.category.key).toBe("moderate");
    expect(v.nowcast).toBe(18.2);
    expect(v.aqi).toBe(68);
    expect(statusView({ ...ok, aqi: 70 }, wd, NOW).aqi).toBe(70); // the server's own AQI wins
    expect(v.chance).toEqual({ pct: 5, bound: null });
    expect(v.sensors).toEqual([{ id: 280474, nowcast: 18.2, fresh: true }, { id: 111, nowcast: null, fresh: false }]);
    expect(v.freshSensors).toBe(1);
    expect(v.distanceKm).toBe(7.93);
    expect(v.updatedAt).toBe(ok.updated_at);
  });

  it("says 'No current data' when the ZIP is missing, has no fresh sensor, or is stale", () => {
    expect(statusView(null, wd, NOW)).toMatchObject({ kind: "no_data", reason: "missing", distanceKm: 7.93 });
    expect(statusView({ ...ok, status: "no_data", nowcast: null }, wd, NOW).reason).toBe("no_data");
    expect(statusView({ ...ok, nowcast: null }, wd, NOW).reason).toBe("no_data");
    const stale = statusView({ ...ok, updated_at: minutesBefore(4 * 60) }, wd, NOW);
    expect(stale).toMatchObject({ kind: "no_data", reason: "stale" });
  });

  it("falls back to the NowCast when the category key is unknown", () => {
    // AQI(18.2) is 68 (alerts/aqi.py); the payload's own aqi wins when present.
    expect(statusView({ ...ok, category: "??", aqi: null }, wd, NOW)).toMatchObject({ aqi: 68 });
    expect(statusView({ ...ok, category: "??" }, wd, NOW).category.key).toBe("moderate");
  });

  it("keeps an active alert unless the status is stale", () => {
    const alert = { level: "orange", kind: "forecast", since_utc: "2026-12-21T02:00:00Z" };
    expect(statusView({ ...ok, active_alert: alert }, wd, NOW).activeAlert)
      .toEqual({ level: "orange", kind: "forecast", since: "2026-12-21T02:00:00Z" });
    expect(statusView({ ...ok, status: "no_data", active_alert: alert }, wd, NOW).activeAlert.level).toBe("orange");
    expect(statusView({ ...ok, active_alert: alert, updated_at: minutesBefore(500) }, wd, NOW).activeAlert).toBeNull();
    expect(normalizeActiveAlert({ level: "toString" })).toBeNull();
    expect(normalizeActiveAlert({ level: "red", kind: "weird" })).toEqual({ level: "red", kind: null, since: null });
  });

  it("treats a missing or old update time as stale", () => {
    expect(isStale(null, NOW)).toBe(true);
    expect(isStale("not a time", NOW)).toBe(true);
    expect(isStale(minutesBefore(60), NOW)).toBe(false);
    expect(isStale(minutesBefore(181), NOW)).toBe(true);
    expect(isStale(minutesBefore(-30), NOW)).toBe(false); // client clock behind the server
  });

  it("lists active alerts, most severe first", () => {
    const fresh = minutesBefore(10);
    const status = normalizeStatus({
      updated_at: fresh,
      zips: {
        75216: { status: "ok", updated_at: fresh, active_alert: { level: "orange", kind: "forecast" } },
        75212: { status: "ok", updated_at: fresh, active_alert: { level: "orange", kind: "sensor_first" } },
        75203: { status: "ok", updated_at: fresh, active_alert: { level: "purple", kind: "sensor_first" } },
        75210: { status: "ok", updated_at: fresh, active_alert: { level: "red", kind: "forecast" } },
        75211: { status: "ok", updated_at: minutesBefore(600), active_alert: { level: "red" } },
        75214: { status: "ok", updated_at: fresh, active_alert: null },
        75215: { status: "ok", updated_at: fresh, active_alert: { level: "toString" } },
      },
    });
    const list = activeAlerts(status, zipIndex, NOW);
    expect(list.map((a) => `${a.zip}:${a.level}`)).toEqual(["75203:purple", "75210:red", "75212:orange", "75216:orange"]);
    expect(list[2].entry.label).toBe("West Dallas");
    expect(activeAlerts(null, zipIndex, NOW)).toEqual([]);
  });

  it("words the update time like the map's sidebar", () => {
    expect(updatedAgo(minutesBefore(0.5), NOW)).toEqual({ key: "updated_just_now" });
    expect(updatedAgo(minutesBefore(5), NOW)).toEqual({ key: "updated_minutes_ago", n: 5 });
    expect(updatedAgo(minutesBefore(119), NOW)).toEqual({ key: "updated_minutes_ago", n: 119 });
    expect(updatedAgo(minutesBefore(125), NOW)).toEqual({ key: "updated_hours_ago", n: 2 });
    expect(updatedAgo(minutesBefore(-5), NOW)).toEqual({ key: "updated_just_now" });
    expect(updatedAgo("nope", NOW)).toBeNull();
  });
});

describe("URL parameters", () => {
  it("reads deep links into the tab", () => {
    expect(readAlertsParams("?tab=alerts&zip=75212")).toEqual({ open: true, zip: "75212", replay: null });
    expect(readAlertsParams("?replay=s123456_20260704T2100"))
      .toEqual({ open: true, zip: null, replay: "s123456_20260704T2100" });
    expect(readAlertsParams("")).toEqual({ open: false, zip: null, replay: null });
    expect(readAlertsParams("?tab=guide&zip=75212").open).toBe(false);
    expect(readAlertsParams("?replay=").open).toBe(false);
  });

  it("writes the tab's state and keeps other parameters", () => {
    expect(alertsSearch("", { open: true })).toBe("?tab=alerts");
    expect(alertsSearch("?utm_source=mail", { open: true, zip: "75212" })).toBe("?utm_source=mail&tab=alerts&zip=75212");
    expect(alertsSearch("?tab=alerts&zip=75212", { open: true, zip: "75216" })).toBe("?tab=alerts&zip=75216");
    expect(alertsSearch("?tab=alerts&zip=75212", { open: true, replay: "abc" })).toBe("?replay=abc");
    expect(alertsSearch("?replay=abc", { open: true })).toBe("?tab=alerts");
  });

  it("drops a link's language once it is read, so that a later choice of language stays", () => {
    expect(alertsSearch("?tab=alerts&zip=75212&lang=es", { open: true, zip: "75212" })).toBe("?tab=alerts&zip=75212");
    expect(alertsSearch("?tab=alerts&lang=es", { open: false })).toBe("");
  });

  it("removes only its own parameters when the tab closes", () => {
    expect(alertsSearch("?tab=alerts&zip=75212&utm_source=mail", { open: false })).toBe("?utm_source=mail");
    expect(alertsSearch("?replay=abc", { open: false })).toBe("");
    expect(alertsSearch("?tab=guide", { open: false })).toBe("?tab=guide");
  });
});

describe("sign-up", () => {
  const good = {
    email: "  someone@example.com ",
    rows: [{ zip: "75212", label: "Home" }, { zip: "", label: "" }, { zip: "75216-0001", label: "" }],
    language: "both",
    level: "sensitive",
    isAdult: true,
    website: "",
  };

  it("builds the request body the API expects", () => {
    const v = validateSignup(good, zipIndex);
    expect(v.ok).toBe(true);
    expect(v.payload).toEqual({
      email: "someone@example.com",
      zips: [{ zip: "75212", label: "Home" }, { zip: "75216", label: null }],
      language: "both",
      level: "sensitive",
      is_adult: true,
      website: "",
    });
  });

  it("defaults the language and level and passes the honeypot through", () => {
    const v = validateSignup({ ...good, language: "fr", level: "", website: "spam" }, zipIndex);
    expect(v.payload).toMatchObject({ language: "both", level: "sensitive", website: "spam" });
    expect(validateSignup({ ...good, language: "es", level: "everyone" }, zipIndex).payload)
      .toMatchObject({ language: "es", level: "everyone" });
  });

  it("reports each problem where it happened", () => {
    const v = validateSignup({
      ...good,
      email: "not-an-email",
      rows: [{ zip: "75212" }, { zip: "76102" }, { zip: "75212" }],
      isAdult: false,
    }, zipIndex);
    expect(v.ok).toBe(false);
    expect(v.payload).toBeNull();
    expect(v.errors).toEqual({ email: "invalid_email", zips: [null, "unknown", "duplicate"], zipsGeneral: null, isAdult: "must_be_adult" });
    expect(validateSignup({ ...good, rows: [{ zip: "7521" }] }, zipIndex).errors.zips).toEqual(["format"]);
  });

  it("needs at least one ZIP and reads at most three rows", () => {
    expect(validateSignup({ ...good, rows: [{ zip: "" }] }, zipIndex).errors.zipsGeneral).toBe("zip_needed");
    const four = validateSignup({ ...good, rows: ["75212", "75216", "75203", "75210"].map((zip) => ({ zip })) }, zipIndex);
    expect(four.payload.zips.map((z) => z.zip)).toEqual(["75212", "75216", "75203"]);
  });

  it("checks email syntax like the API, up to 254 characters", () => {
    expect(validEmail("a@b.co")).toBe(true);
    expect(validEmail(`${"a".repeat(243)}@example.co`)).toBe(true); // 254 characters
    expect(validEmail(`${"a".repeat(244)}@example.co`)).toBe(false); // 255
    for (const good of ["first.last+tag@sub.example.org", "o'brien@example.ie", " UPPER@EXAMPLE.COM "]) {
      expect(validEmail(good), good).toBe(true);
    }
    // Each of these is refused by alerts/api.py valid_email, so the form refuses it too.
    for (const bad of ["", "a@b", "a b@c.de", "@b.co", "a@.co x", "josé@example.com", "a@b_c.com",
      "a@-b.com", "a@b-.com", "a@b..com", "a@b.co.", "\"quoted\"@example.com", "a@[127.0.0.1]"]) {
      expect(validEmail(bad), bad).toBe(false);
    }
  });

  it.each([
    [400, { detail: "invalid_email" }, "invalid_email"],
    [400, { detail: "invalid_zips" }, "invalid_zips"],
    [400, { detail: "must_be_adult" }, "must_be_adult"],
    [400, { detail: "invalid_language" }, "invalid_form"],
    [422, { detail: [{ loc: ["body", "email"] }] }, "invalid_form"],
    [429, { detail: "rate_limited" }, "rate_limited"],
    [429, null, "rate_limited"],
    [503, { detail: "not_configured" }, "not_configured"],
    [503, null, "network"],
    [502, null, "network"],
    [504, null, "network"],
    [0, null, "network"],
    [500, { detail: "Internal Server Error" }, "server"],
  ])("HTTP %i %j -> %s", (status, body, code) => {
    expect(signupErrorCode(status, body)).toBe(code);
  });
});

describe("replay helpers", () => {
  const replay = normalizeReplay(replaySample);

  it("reads the fixture in the contract format", () => {
    expect(replay.hours).toHaveLength(19);
    expect(replay.hours[0].offsetH).toBe(-12);
    expect(replay.hours[18].offsetH).toBe(6);
    expect(replay.threshold).toBe(0.31);
    expect(replay.firstAlert).toBe(10);
    expect(replay.hours[10]).toMatchObject({ offsetH: -2, alert: true, reason: "forecast" });
    expect(replay.onset).toBe(12);
    expect(replay.hours[12].category.key).toBe("usg");
    expect(replay.hours[4]).toMatchObject({ offsetH: -8, nowcast: null, category: null, prob: null, aqi: null });
    expect(leadHours(replay)).toBe(2);
  });

  it("rejects files it cannot draw and tidies the rest", () => {
    for (const bad of [null, {}, { hours: [] }, { hours: [{ offset_h: 0 }] }, { hours: "x" }]) {
      expect(normalizeReplay(bad)).toBeNull();
    }
    const r = normalizeReplay({
      threshold: 2,
      hours: [
        { offset_h: 1, nowcast: 40, prob: 1.7, alert: false, reason: "forecast" },
        { offset_h: 0, nowcast: 36, prob: -1, alert: true, reason: "made_up" },
        { offset_h: "x", nowcast: 5 },
      ],
    });
    expect(r.hours.map((h) => h.offsetH)).toEqual([0, 1]);
    expect(r.hours.map((h) => h.prob)).toEqual([0, 1]);
    expect(r.hours.map((h) => h.reason)).toEqual([null, null]);
    expect(r.threshold).toBeNull();
    expect(r.hours[0].aqi).toBe(aqiFromNowcast(36));
  });

  it("finds onset from the first orange hour when offset 0 is missing", () => {
    const r = normalizeReplay({ hours: [{ offset_h: -1, nowcast: 20 }, { offset_h: 1, nowcast: 40 }] });
    expect(r.onset).toBe(1);
    expect(r.firstAlert).toBe(-1);
    expect(leadHours(r)).toBeNull();
  });

  it("describes each frame", () => {
    expect(replayFrame(replay, 9)).toMatchObject({ alertSent: false, isAlertHour: false, onsetReached: false });
    expect(replayFrame(replay, 10)).toMatchObject({ alertSent: true, isAlertHour: true, reason: "forecast" });
    expect(replayFrame(replay, 11)).toMatchObject({ alertSent: true, isAlertHour: false, onsetReached: false, reason: null });
    expect(replayFrame(replay, 12)).toMatchObject({ onsetReached: true, isOnsetHour: true });
    expect(replayFrame(replay, 12).hour.category.color).toBe("#FF7E00"); // the sensor turns orange at onset
    expect(replayFrame(replay, -5).index).toBe(0);
    expect(replayFrame(replay, 99).index).toBe(18);
  });

  // The 6-hour cooldown lets an alert at -9 be followed by another at -3. The
  // evaluation credits the event to the one in the 3 hours before onset
  // (first_alert_offset_h), so the lead time shown must be 3 h, not 9 h.
  const twoAlerts = () => {
    const hours = replaySample.hours.map((h) => ({ ...h, alert: false, reason: null }));
    const at = (off, reason) => Object.assign(hours.find((h) => h.offset_h === off), { alert: true, reason });
    at(-9, "forecast");
    at(-3, "sensor_first_nearby");
    return { ...replaySample, first_alert_offset_h: -3, first_alert_reason: "sensor_first_nearby", hours };
  };

  it("credits the event to the alert the file names, not an earlier one", () => {
    const r = normalizeReplay(twoAlerts());
    expect(r.hours[r.firstAlert].offsetH).toBe(-3);
    expect(leadHours(r)).toBe(3);
    // Without first_alert_offset_h, or when it names an hour with no alert, the first alert is used.
    const { first_alert_offset_h: _, ...noOffset } = twoAlerts();
    expect(normalizeReplay(noOffset).hours[normalizeReplay(noOffset).firstAlert].offsetH).toBe(-9);
    const wrong = normalizeReplay({ ...twoAlerts(), first_alert_offset_h: -5 });
    expect(wrong.hours[wrong.firstAlert].offsetH).toBe(-9);
    expect(normalizeReplay(replaySample).firstAlert).toBe(10); // the fixture's -2 either way
  });

  it("reports every alert hour in the frame text, the earlier one included", () => {
    const r = normalizeReplay(twoAlerts());
    const idx = (off) => r.hours.findIndex((h) => h.offsetH === off);
    expect(replayFrame(r, idx(-10))).toMatchObject({ alertSent: false, isAlertHour: false });
    expect(replayFrame(r, idx(-9))).toMatchObject({ alertSent: true, isAlertHour: true, reason: "forecast" });
    expect(replayFrame(r, idx(-6))).toMatchObject({ alertSent: true, isAlertHour: false, reason: null });
    expect(replayFrame(r, idx(-3))).toMatchObject({ alertSent: true, isAlertHour: true, reason: "sensor_first_nearby" });
  });

  it("keeps frame numbers in range", () => {
    expect(clampIndex(3.4, 19)).toBe(3);
    expect(clampIndex("7", 19)).toBe(7);
    expect(clampIndex(NaN, 19)).toBe(0);
    expect(clampIndex(5, 0)).toBe(0);
    expect(nearestIndex(replay.hours, -2.4)).toBe(10);
    expect(nearestIndex(replay.hours, 40)).toBe(18);
  });

  it("splits lines where an hour is missing", () => {
    const prob = lineRuns(replay.hours, "prob");
    expect(prob.map((run) => [run[0][0], run[run.length - 1][0], run.length])).toEqual([[-12, -9, 4], [-7, 6, 14]]);
    const gap = [{ offsetH: 0, nowcast: 1 }, { offsetH: 2, nowcast: 2 }, { offsetH: 3, nowcast: 3 }];
    expect(lineRuns(gap, "nowcast")).toEqual([[[0, 1]], [[2, 2], [3, 3]]]);
    expect(isolatedPoints(gap, "nowcast")).toEqual([[0, 1]]);
    expect(isolatedPoints(replay.hours, "nowcast")).toEqual([]);
  });

  it("colors the NowCast line from each hour's AQI category", () => {
    const runs = nowcastColorRuns(replay.hours);
    expect(runs.map((r) => r.category)).toEqual(["moderate", "moderate", "usg", "unhealthy", "usg", "moderate"]);
    expect(runs.map((r) => r.color)).toEqual(["#FFFF00", "#FFFF00", "#FF7E00", "#FF0000", "#FF7E00", "#FFFF00"]);
    // Colors change halfway between hours of different categories.
    expect(runs.map((r) => [r.points[0][0], r.points[r.points.length - 1][0]]))
      .toEqual([[-12, -9], [-7, -0.5], [-0.5, 0.5], [0.5, 2.5], [2.5, 5.5], [5.5, 6]]);
    // Every whole hour on a run has that run's category.
    for (const run of runs) {
      for (const [x] of run.points.filter(([px]) => Number.isInteger(px))) {
        expect(replay.hours.find((h) => h.offsetH === x).category.key).toBe(run.category);
      }
    }
  });

  it("picks a NowCast axis that always shows the orange line", () => {
    expect(nowcastAxis(replay.hours)).toEqual({ max: 80, ticks: [0, 20, 40, 60, 80] });
    expect(nowcastAxis([{ nowcast: null }])).toEqual({ max: 60, ticks: [0, 20, 40, 60] });
    expect(nowcastAxis([{ nowcast: 150 }]).max).toBe(200);
    expect(nowcastAxis([{ nowcast: 300 }])).toEqual({ max: 400, ticks: [0, 100, 200, 300, 400] });
  });

  it("formats Dallas local hours without shifting time zones", () => {
    expect(formatLocalHour("2026-07-04T21:00", "en")).toBe("Jul 4, 9 PM");
    expect(formatLocalHour("2026-07-04T21:00", "es")).toBe("4 jul, 9 p. m.");
    expect(formatLocalHour("2026-07-05T00:00", "en")).toBe("Jul 5, 12 AM");
    expect(formatLocalHour("2026-07-05T00:00", "es")).toBe("5 jul, 12 a. m.");
    expect(formatLocalHour("2026-07-04T12:00", "en")).toBe("Jul 4, 12 PM");
    expect(formatLocalHour("July 4", "en")).toBeNull();
    expect(formatLocalHour(null, "en")).toBeNull();
    expect([-12, 0, 3].map(offsetLabel)).toEqual(["-12 h", "0", "+3 h"]);
  });

  it("puts an x tick every 3 hours, onset included", () => {
    expect(offsetTicks(-12, 6)).toEqual([-12, -9, -6, -3, 0, 3, 6]);
    expect(offsetTicks(-11, 5)).toEqual([-9, -6, -3, 0, 3]);
    expect(Object.is(offsetTicks(-3, 0)[1], 0)).toBe(true); // 0, not -0
    expect(offsetTicks(null, 6)).toEqual([]);
  });

  it("colors the replay's sensor dot glow from a hex color", () => {
    expect(hexToRgba("#FF7E00", 0.45)).toBe("rgba(255, 126, 0, 0.45)");
    expect(hexToRgba("#00e400", 1)).toBe("rgba(0, 228, 0, 1)");
    expect(hexToRgba("orange", 1)).toBeNull();
    expect(hexToRgba(null, 1)).toBeNull();
  });
});

// A replay row's time_local and time_utc are the START of the hour whose
// average it holds; the reading exists only at the END of the hour, which is
// when the hourly job could first send an alert for it (run_hourly stamps an
// alert since_utc = the hour + 1 h). The replay shows every hour at its end.
describe("replay times: each hour at its end, when its reading was complete", () => {
  // A replay file from UTC starts and their Dallas local starts (checked
  // against Python's zoneinfo for America/Chicago).
  const rows = (pairs) => ({
    hours: pairs.map(([utc, local], i) => ({
      offset_h: i - 1, time_utc: utc, time_local: local, nowcast: 20 + i, prob: 0.1,
    })),
  });

  it("uses the next row's own local time, across midnight", () => {
    const r = normalizeReplay(replaySample);
    const starts = replaySample.hours.map((hr) => hr.time_local);
    expect(r.hours.slice(0, -1).map((hr) => hr.endLocal)).toEqual(starts.slice(1));
    expect(r.hours[14]).toMatchObject({ timeLocal: "2026-07-04T23:00", endLocal: "2026-07-05T00:00" });
    // The last hour has no row after it: 3 AM CDT (08:00Z) ends at 4 AM.
    expect(r.hours[18]).toMatchObject({ timeLocal: "2026-07-05T03:00", endLocal: "2026-07-05T04:00" });
  });

  it("shows the alert and onset one hour after their start, so the lead is unchanged", () => {
    const r = normalizeReplay(replaySample);
    expect(replayHourTime(r.hours[r.firstAlert], "en")).toBe("Jul 4, 8 PM"); // the 7 PM hour
    expect(replayHourTime(r.hours[r.onset], "en")).toBe("Jul 4, 10 PM"); // the 9 PM hour
    expect(replayHourTime(r.hours[r.onset], "es")).toBe("4 jul, 10 p. m.");
    expect(leadHours(r)).toBe(2);
  });

  it("handles the end of daylight saving time (1 AM comes twice)", () => {
    const r = normalizeReplay(rows([
      ["2026-11-01T05:00:00Z", "2026-11-01T00:00"], // 12 AM CDT
      ["2026-11-01T06:00:00Z", "2026-11-01T01:00"], // 1 AM CDT
      ["2026-11-01T07:00:00Z", "2026-11-01T01:00"], // 1 AM CST
      ["2026-11-01T08:00:00Z", "2026-11-01T02:00"], // 2 AM CST
    ]));
    expect(r.hours.map((hr) => hr.endLocal))
      .toEqual(["2026-11-01T01:00", "2026-11-01T01:00", "2026-11-01T02:00", "2026-11-01T03:00"]);
    // Adding an hour to the local start would have said 2 AM for the 1 AM CDT hour.
    const fixture = normalizeReplay(replayDstFall);
    const at = (off) => fixture.hours.find((hr) => hr.offsetH === off);
    expect([-2, -1, 0, 1].map((off) => at(off).endLocal))
      .toEqual(["2026-11-01T01:00", "2026-11-01T01:00", "2026-11-01T02:00", "2026-11-01T03:00"]);
    expect(at(6).endLocal).toBe("2026-11-01T08:00");
    expect(leadHours(fixture)).toBe(1);
  });

  it("handles the start of daylight saving time (2 AM never happens)", () => {
    const r = normalizeReplay(rows([
      ["2026-03-08T06:00:00Z", "2026-03-08T00:00"], // 12 AM CST
      ["2026-03-08T07:00:00Z", "2026-03-08T01:00"], // 1 AM CST
      ["2026-03-08T08:00:00Z", "2026-03-08T03:00"], // 3 AM CDT
    ]));
    expect(r.hours.map((hr) => hr.endLocal)).toEqual(["2026-03-08T01:00", "2026-03-08T03:00", "2026-03-08T04:00"]);
  });

  it("gets the last hour right when its end is the DST change itself", () => {
    // No row after these: the end is read in Dallas time, not with the start's offset.
    expect(hourEndLocal("2026-11-01T01:00", "2026-11-01T06:00:00Z")).toBe("2026-11-01T01:00"); // 1 AM CDT -> 1 AM CST
    expect(hourEndLocal("2026-03-08T01:00", "2026-03-08T07:00:00Z")).toBe("2026-03-08T03:00"); // 1 AM CST -> 3 AM CDT
  });

  it("rolls over midnight, months, years and leap days", () => {
    expect(hourEndLocal("2026-07-04T23:00", "2026-07-05T04:00:00Z")).toBe("2026-07-05T00:00");
    expect(hourEndLocal("2026-11-30T23:00", "2026-12-01T05:00:00Z")).toBe("2026-12-01T00:00");
    expect(hourEndLocal("2026-12-31T23:00", "2027-01-01T05:00:00Z")).toBe("2027-01-01T00:00");
    expect(hourEndLocal("2028-02-28T23:00", "2028-02-29T05:00:00Z")).toBe("2028-02-29T00:00");
    expect(formatLocalHour(hourEndLocal("2026-12-31T23:00", "2027-01-01T05:00:00Z"), "en")).toBe("Jan 1, 12 AM");
  });

  it("falls back to the file's own UTC offset without time zone data", () => {
    const spy = vi.spyOn(Intl, "DateTimeFormat").mockImplementation(function noTimeZoneData() {
      throw new Error("no time zone data");
    });
    try {
      // Summer (UTC-5) and winter (UTC-6) offsets both come from the file, not a fixed -6.
      expect(hourEndLocal("2026-07-05T03:00", "2026-07-05T08:00:00Z")).toBe("2026-07-05T04:00");
      expect(hourEndLocal("2026-12-31T23:00", "2027-01-01T05:00:00Z")).toBe("2027-01-01T00:00");
      // The next row still wins, so a DST change inside the replay stays right.
      const next = new Map([[Date.parse("2026-11-01T07:00:00Z"), "2026-11-01T01:00"]]);
      expect(hourEndLocal("2026-11-01T01:00", "2026-11-01T06:00:00Z", next)).toBe("2026-11-01T01:00");
      expect(normalizeReplay(replayDstFall).hours.map((hr) => hr.endLocal).slice(0, -1))
        .toEqual(replayDstFall.hours.slice(1).map((hr) => hr.time_local));
    } finally {
      spy.mockRestore();
    }
  });

  it("trusts the file over the time zone data when they disagree", () => {
    // Local times 7 hours behind UTC are not Dallas time: keep the file's own offset.
    expect(hourEndLocal("2026-07-04T21:00", "2026-07-05T04:00:00Z")).toBe("2026-07-04T22:00");
  });

  it("adds an hour to the local time when there is no usable UTC time", () => {
    expect(hourEndLocal("2026-07-04T23:00", null)).toBe("2026-07-05T00:00");
    expect(hourEndLocal("2026-07-04T23:00", "2026-07-05T04:00:00")).toBe("2026-07-05T00:00"); // no zone: not trusted
    expect(hourEndLocal("2026-07-04T23:00", "not a time")).toBe("2026-07-05T00:00");
  });

  it("gives no time for an unreadable local time, and the player shows the offset instead", () => {
    for (const bad of [null, "", "July 4", "2026-02-30T10:00", "2026-07-04T24:00", "2026-07-04T10:60", "2026-13-01T10:00"]) {
      expect(hourEndLocal(bad, "2026-07-05T04:00:00Z"), String(bad)).toBeNull();
    }
    const r = normalizeReplay({ hours: [{ offset_h: -1, nowcast: 20 }, { offset_h: 0, nowcast: 40 }] });
    expect(r.hours.map((hr) => hr.endLocal)).toEqual([null, null]);
    expect(r.hours.map((hr) => replayHourTime(hr, "en"))).toEqual(["-1 h", "0"]);
  });
});

describe("replay chart labels", () => {
  // The chart is 356 units wide; onset (offset 0) sits near x = 240.
  const W = 356;
  const label = (placed, key) => placed.find((p) => p.key === key);
  const span = (p, charW = 5.8) => (p.anchor === "end"
    ? [p.labelX - p.text.length * charW, p.labelX]
    : [p.labelX, p.labelX + p.text.length * charW]);

  it("keeps a lower label off the upper event's line (both labels to the left)", () => {
    const placed = layoutEventLabels([
      { key: "alert", x: 207, text: "Alert sent" },
      { key: "onset", x: 242, text: "Air turned orange" },
    ], W);
    expect(placed.map((p) => p.anchor)).toEqual(["end", "end"]);
    expect(label(placed, "onset").row).toBe(0);
    expect(label(placed, "alert").row).toBe(1);
    const [from, to] = span(label(placed, "alert"));
    expect(242 < from || 242 > to).toBe(true);
  });

  it("does the same in Spanish and when the alert comes after onset", () => {
    for (const events of [
      [{ key: "alert", x: 207, text: "Alerta enviada" }, { key: "onset", x: 242, text: "El aire llegó a naranja" }],
      [{ key: "onset", x: 242, text: "Air turned orange" }, { key: "alert", x: 294, text: "Alert sent" }],
    ]) {
      const placed = layoutEventLabels(events, W);
      const upper = placed.find((p) => p.row === 0);
      const lower = placed.find((p) => p.row === 1);
      const [from, to] = span(lower);
      expect(upper.x < from || upper.x > to).toBe(true);
      for (const p of placed) {
        const [a, b] = span(p);
        expect(a).toBeGreaterThanOrEqual(0);
        expect(b).toBeLessThanOrEqual(W);
      }
    }
  });

  it("points labels right when they do not fit on the left", () => {
    const placed = layoutEventLabels([
      { key: "alert", x: 40, text: "Alert sent" },
      { key: "onset", x: 75, text: "Air turned orange" },
    ], W);
    expect(placed.map((p) => p.anchor)).toEqual(["start", "start"]);
    expect(label(placed, "alert").row).toBe(0);
    expect(label(placed, "onset").row).toBe(1);
  });

  it("handles one event, none, and bad input", () => {
    expect(layoutEventLabels([{ key: "onset", x: 242, text: "Air turned orange" }], W))
      .toEqual([{ key: "onset", x: 242, text: "Air turned orange", anchor: "end", labelX: 238, row: 0 }]);
    expect(layoutEventLabels([], W)).toEqual([]);
    expect(layoutEventLabels([{ key: "x", x: NaN, text: "x" }, null], W)).toEqual([]);
  });
});

// ── Translations ────────────────────────────────────────────────────────────

// Calls every function in the tree with sample arguments and collects
// [path, value] pairs, so each string can be checked in both languages.
function flatten(node, path = "alerts", out = [], args = [3, "x", 2]) {
  if (typeof node === "function") {
    out.push([path, node(...args)]);
  } else if (node && typeof node === "object") {
    for (const [k, v] of Object.entries(node)) flatten(v, `${path}.${k}`, out, args);
  } else {
    out.push([path, node]);
  }
  return out;
}

function shape(node) {
  if (typeof node === "function") return `fn/${node.length}`;
  if (node && typeof node === "object") {
    return Object.fromEntries(Object.keys(node).sort().map((k) => [k, shape(node[k])]));
  }
  return typeof node;
}

describe("Alerts translations", () => {
  const en = t("en", "alerts");
  const es = t("es", "alerts");

  it("has the same keys and argument counts in English and Spanish", () => {
    expect(typeof en).toBe("object");
    expect(shape(es)).toEqual(shape(en));
  });

  it.each(["en", "es"])("%s strings render, without em dashes", (lang) => {
    for (const [path, value] of flatten(t(lang, "alerts"))) {
      expect(typeof value, path).toBe("string");
      expect(value.length, path).toBeGreaterThan(0);
      expect(value, path).not.toContain(EM_DASH);
      expect(value, path).not.toMatch(/undefined|null|NaN|\[object/);
    }
  });

  it("translates the tab name", () => {
    expect(t("en", "tabs.alerts")).toBe("Alerts");
    expect(t("es", "tabs.alerts")).toBe("Alertas");
  });

  it("uses the exact privacy note", () => {
    expect(t("en", "alerts.signup.privacy")).toBe(
      "We keep your email, your alert choices and which alerts we send you. No account, no password. Unsubscribe anytime and your info is deleted.");
    expect(t("es", "alerts.signup.privacy")).toBe(
      "Guardamos su correo electrónico, sus opciones de alerta y qué alertas le enviamos. Sin cuenta y sin contraseña. Cancele su suscripción cuando quiera y su información se borrará.");
  });

  it("counts only the sensors with a current reading in the NowCast label", () => {
    expect(t("en", "alerts.nowcast_note", 1, 1)).toBe("NowCast PM2.5 at the sensor this ZIP code uses");
    expect(t("en", "alerts.nowcast_note", 3, 3)).toBe("Highest NowCast PM2.5 of the 3 sensors this ZIP code uses");
    expect(t("en", "alerts.nowcast_note", 2, 3)).toBe("Highest NowCast PM2.5 of the 2 sensors with a current reading");
    expect(t("en", "alerts.nowcast_note", 1, 3)).toBe("NowCast PM2.5 at the one sensor with a current reading");
    expect(t("es", "alerts.nowcast_note", 2, 3)).toBe("El NowCast de PM2.5 más alto de los 2 sensores con una lectura actual");
    expect(t("es", "alerts.nowcast_note", 1, 1)).toBe("NowCast de PM2.5 en el sensor que usa este código postal");
  });

  it("uses the exact distance note (alerts/templates.py DISTANCE_NOTE)", () => {
    expect(t("en", "alerts.distance_note", "5")).toBe(
      "The closest sensor is about 5 miles away, so the air where you are may be different.");
    expect(t("es", "alerts.distance_note", "5")).toBe(
      "El sensor más cercano está a unas 5 millas, así que el aire donde usted está puede ser diferente.");
    expect(t("en", "alerts.distance_note", "1")).toContain("about 1 mile away");
    expect(t("es", "alerts.distance_note", "1")).toContain("está a cerca de 1 milla, así");
  });

  it("names every AQI category in both languages", () => {
    const names = (lang) => AQI_CATEGORIES.map((c) => t(lang, `alerts.category.${c.key}`));
    expect(names("en")).toEqual(["Good", "Moderate", "Unhealthy for Sensitive Groups", "Unhealthy", "Very Unhealthy", "Hazardous"]);
    expect(names("es")).toEqual(["Buena", "Moderada", "Insalubre para grupos sensibles", "Insalubre", "Muy insalubre", "Peligrosa"]);
  });

  it("has a message for every sign-up error code and ZIP error", () => {
    for (const lang of ["en", "es"]) {
      for (const code of ["invalid_email", "invalid_zips", "must_be_adult", "rate_limited", "not_configured", "network", "invalid_form", "server"]) {
        expect(t(lang, `alerts.signup.errors.${code}`)).not.toBe(`alerts.signup.errors.${code}`);
      }
      for (const code of ["empty", "format", "duplicate"]) {
        expect(typeof t(lang, `alerts.err_zip.${code}`)).toBe("string");
      }
      expect(t(lang, "alerts.err_zip.unknown", "76102")).toContain("76102");
    }
  });

  it("links to AirNow", () => {
    expect(AIRNOW_URL).toBe("https://www.airnow.gov/");
  });

  // The Spanish ZIP label starts with the article: "el código postal 75001".
  it("contracts 'a el' to 'al' before a Spanish ZIP label and leaves names alone", () => {
    expect(t("es", "alerts.map_sensor_nearest", "el código postal 75001", "6"))
      .toBe("Sensor más cercano al código postal 75001, a unas 6 millas");
    expect(t("es", "alerts.map_sensor_nearest", "West Dallas (75212)", "1"))
      .toBe("Sensor más cercano a West Dallas (75212), a cerca de 1 milla");
    // A proper name keeps its article whole: "a El Paso", never "al Paso".
    expect(t("es", "alerts.map_sensor_nearest", "El Paso", "9")).toBe("Sensor más cercano a El Paso, a unas 9 millas");
    expect(t("en", "alerts.map_sensor_nearest", "ZIP 75001", "6")).toBe("Closest sensor to ZIP 75001, about 6 miles away");
  });

  it("writes every ZIP's map tooltip without 'a el' or 'de el'", () => {
    const wrong = /\b(?:[Aa]|[Dd]e) el\b/;
    for (const zip of Object.keys(zipIndex.zips)) {
      const hl = zipHighlight(zipIndex, zip);
      const lines = [
        t("es", "alerts.map_sensor_nearest", hl.place.es, hl.nearestMilesText ?? "1"),
        t("es", "alerts.map_sensor_used", hl.place.es),
        t("es", "alerts.map_chip", hl.place.es),
      ];
      for (const line of lines) expect(line, zip).not.toMatch(wrong);
      expect(lines[0], zip).toMatch(zipEntry(zipIndex, zip).named ? /^Sensor más cercano a [^e]/ : /^Sensor más cercano al código postal \d{5}, a (?:cerca de 1 milla|unas \d+ millas)$/);
    }
    expect(t("es", "alerts.map_sensor_nearest", zipHighlight(zipIndex, "75001").place.es, "6"))
      .toBe("Sensor más cercano al código postal 75001, a unas 6 millas");
  });

  it("has no Spanish Alerts string with 'a el' or 'de el' when given a ZIP label", () => {
    const place = "el código postal 75001";
    const strings = flatten(t("es", "alerts"), "alerts", [], [place, place, place]);
    expect(strings.length).toBeGreaterThan(100);
    for (const [path, value] of strings) expect(value, path).not.toMatch(/\b(?:[Aa]|[Dd]e) el\b/);
  });

  it("says ICA in Spanish, like the Spanish emails, and AQI in English", () => {
    expect(t("en", "alerts.aqi", 87)).toBe("AQI 87");
    expect(t("es", "alerts.aqi", 87)).toBe("ICA 87");
    expect(t("en", "alerts.replay.table.category")).toBe("AQI category");
    expect(t("es", "alerts.replay.table.category")).toBe("Categoría del ICA");
    expect(t("es", "alerts.official_note")).toContain("Índice de Calidad del Aire (ICA)");
    for (const [path, value] of flatten(t("es", "alerts"))) expect(value, path).not.toMatch(/\bAQI\b/);
  });

  it("says replay times are when each hour's reading was complete", () => {
    expect(t("en", "alerts.replay.times_note"))
      .toBe("Times are Dallas local time. Each one is when that hour's reading was complete.");
    expect(t("es", "alerts.replay.times_note"))
      .toBe("Las horas están en hora local de Dallas. Cada una marca el momento en que se completó la lectura de esa hora.");
  });
});
