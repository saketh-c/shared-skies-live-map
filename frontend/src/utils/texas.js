/**
 * Which map dots are inside Texas.
 *
 * The live PurpleAir and EPA AirNow feeds cover a box around Texas (it reaches
 * into Oklahoma, New Mexico, Louisiana, Arkansas and Mexico), and the model,
 * the calibration and the sensor-placement coverage get every reading in it.
 * The map draws only the dots inside the state.
 *
 * inTexas(lat, lon): inside the outline of the census tracts the map colors
 * (data/texas_outline.json: their union with the gaps between tracts filled,
 * simplified to about 200 m). A dot within about 200 m of the state line can
 * therefore land on either side of it.
 *
 * isTexasMonitor(monitor): an EPA monitor whose AQS site id has Texas's state
 * code, 48 (first in a 9-digit AQSID, after the 840 country code in a 12-digit
 * FullAQSID), so a Texas monitor right on the Rio Grande still counts. A
 * monitor without such an id falls back to inTexas.
 */
import outline from "../data/texas_outline.json";

const RING = outline.ring;
const N = RING.length / 2;

let minLon = Infinity;
let maxLon = -Infinity;
let minLat = Infinity;
let maxLat = -Infinity;
for (let i = 0; i < N; i++) {
  const lon = RING[2 * i];
  const lat = RING[2 * i + 1];
  if (lon < minLon) minLon = lon;
  if (lon > maxLon) maxLon = lon;
  if (lat < minLat) minLat = lat;
  if (lat > maxLat) maxLat = lat;
}

/** The same outline as GeoJSON, for the map's place names. */
export const TEXAS_POLYGON = {
  type: "Polygon",
  coordinates: [Array.from({ length: N + 1 }, (_, i) => [RING[2 * (i % N)], RING[2 * (i % N) + 1]])],
};

const isFiniteNumber = (v) => typeof v === "number" && Number.isFinite(v);

export function inTexas(lat, lon) {
  if (!isFiniteNumber(lat) || !isFiniteNumber(lon)) return false;
  if (lat < minLat || lat > maxLat || lon < minLon || lon > maxLon) return false;
  // Even-odd ray cast along the latitude line, toward increasing longitude.
  let inside = false;
  for (let i = 0, j = N - 1; i < N; j = i++) {
    const xi = RING[2 * i];
    const yi = RING[2 * i + 1];
    const xj = RING[2 * j];
    const yj = RING[2 * j + 1];
    if ((yi > lat) !== (yj > lat) && lon < ((xj - xi) * (lat - yi)) / (yj - yi) + xi) {
      inside = !inside;
    }
  }
  return inside;
}

const AQSID_RE = /^\d{9}$/;
const FULL_AQSID_RE = /^840\d{9}$/;

export function isTexasMonitor(monitor) {
  const id = monitor?.id == null ? "" : String(monitor.id);
  if (AQSID_RE.test(id)) return id.startsWith("48");
  if (FULL_AQSID_RE.test(id)) return id.slice(3, 5) === "48";
  return inTexas(monitor?.lat, monitor?.lon);
}
