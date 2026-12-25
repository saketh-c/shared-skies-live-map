/**
 * What the map's tooltips say, for both map engines (MapGL and MapClassic).
 * Text only: monitor and place names come from outside feeds, so the engines
 * put these strings on the page as text, never as HTML.
 */
import { t } from "../../i18n.js";
import { pm25ToEpaAqi } from "../../utils/aqi.js";

export const isNum = (v) => typeof v === "number" && Number.isFinite(v);
const fmt1 = (v) => Number(v).toFixed(1);

/** Census GEOIDs are 11 digits; a number loses nothing but a leading zero. */
export function normGeoid(val) {
  if (!val) return "";
  return String(val).padStart(11, "0");
}

/** A tract's hover card, or null while there is no prediction for it. */
export function tractTip(pred, rawName, geoid, lang) {
  if (!pred) return null;
  // The name is the English "Census Tract NNNN"; strip it so Spanish doesn't
  // get "Tracto censal Census Tract NNNN".
  const tractNum = String(rawName ?? geoid).replace(/^Census Tract\s*/i, "");
  return {
    name: `${t(lang, "census_tract_prefix")} ${tractNum}`,
    pm25: pred.pm25,
    epaAqi: pred.epa_aqi ?? pm25ToEpaAqi(pred.pm25),
    color: pred.color,
    category: pred.category,
    county: pred.county ? pred.county.replace(/ County$/i, "") : "",
  };
}

/** A live PurpleAir dot. The raw reading is shown only when calibration moved it. */
export function sensorTip(sensor, calibrated, lang) {
  const showRaw = calibrated && isNum(sensor.pm25_raw) && Math.abs(sensor.pm25_raw - sensor.pm25) >= 0.05;
  return {
    title: t(lang, "sensor_tip_title"),
    lines: [t(lang, "sensor_tip_value", fmt1(sensor.pm25), showRaw ? fmt1(sensor.pm25_raw) : null)],
  };
}

/** An EPA AirNow monitor. */
export function monitorTip(monitor, lang) {
  const lines = [t(lang, "monitor_tip_value", fmt1(monitor.pm25), isNum(monitor.hours) ? monitor.hours : null)];
  if (isNum(monitor.map_pm25)) lines.push(t(lang, "monitor_tip_map", fmt1(monitor.map_pm25)));
  return { title: t(lang, "monitor_tip_title", monitor.name || monitor.id || ""), lines };
}

/** The place name an alert highlight belongs to, in the page's language. */
export function alertPlace(highlight, lang) {
  return highlight.place?.[lang] ?? highlight.place?.en ?? highlight.zip;
}

/** A sensor highlighted from the Alerts tab ("Show sensors on map"). */
export function alertSensorTip(sensor, highlight, lang) {
  const place = alertPlace(highlight, lang);
  return {
    title: t(lang, "alerts.map_sensor_title", sensor.id),
    lines: [highlight.usesNearest && highlight.nearestMilesText
      ? t(lang, "alerts.map_sensor_nearest", place, highlight.nearestMilesText)
      : t(lang, "alerts.map_sensor_used", place)],
  };
}

/** The four corners that hold an alert highlight's sensors and its ZIP code. */
export function alertBounds(highlight) {
  const points = (highlight?.sensors || [])
    .filter((s) => isNum(s?.lat) && isNum(s?.lon)).map((s) => [s.lat, s.lon]);
  const b = highlight?.bbox;
  if (Array.isArray(b) && b.length === 4 && b.every(isNum)) points.push([b[0], b[1]], [b[2], b[3]]);
  if (!points.length) return null;
  const lats = points.map((p) => p[0]);
  const lons = points.map((p) => p[1]);
  return { south: Math.min(...lats), west: Math.min(...lons), north: Math.max(...lats), east: Math.max(...lons) };
}
