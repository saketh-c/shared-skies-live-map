/** The map's point lists and the alerts area as GeoJSON, ready for its sources. */
import { pm25Color } from "../../utils/aqi.js";
import { inTexas } from "../../utils/texas.js";

const collection = (features) => ({ type: "FeatureCollection", features });
const point = (lon, lat, properties) => ({
  type: "Feature", geometry: { type: "Point", coordinates: [lon, lat] }, properties,
});

/** Live PurpleAir or EPA dots. `i` is the place in the list, to find the reading again. */
export function readingPoints(list) {
  return collection((list ?? []).map((d, i) => point(d.lon, d.lat, { i, color: pm25Color(d.pm25) })));
}

/** Sensors the placement counts as existing: only the ones inside Texas are drawn. */
export function existingPoints(list) {
  return collection((list ?? []).filter((s) => inTexas(s?.lat, s?.lon)).map((s) => point(s.lon, s.lat, {})));
}

/** Recommended sensors, best rank last so the most important ones sit on top. */
export function recommendedPoints(list) {
  const rank = (s) => s.placement_rank ?? 99;
  return collection((list ?? [])
    .map((s, i) => ({ s, i }))
    .sort((a, b) => rank(b.s) - rank(a.s))
    .map(({ s, i }) => point(s.lon, s.lat, { i, rank: s.placement_rank ?? "", top: rank(s) <= 3 })));
}

export function alertSensorPoints(highlight) {
  return collection((highlight?.sensors ?? []).map((s, i) => point(s.lon, s.lat, { i })));
}

const UNIT = 1e5; // data/alerts_area.json counts in steps of 1 / UNIT degrees

/**
 * data/alerts_area.json written out: {bounds, outline, holes, zips: [{zip, label,
 * geometry}]}. The file holds each border once and names it by number; ~n is
 * border n backwards (alerts/map_area.py, which writes it, explains the format).
 */
export function unpackArea(packed) {
  const lines = packed.lines.map((steps) => {
    const out = [];
    for (let i = 0, x = 0, y = 0; i < steps.length; i += 2) {
      x += steps[i];
      y += steps[i + 1];
      out.push([x / UNIT, y / UNIT]);
    }
    return out;
  });
  const ring = (refs) => refs.flatMap((ref, k) => {
    const line = ref < 0 ? lines[~ref].slice().reverse() : lines[ref];
    return k ? line.slice(1) : line; // a line starts where the one before it ends
  });
  const geometry = (polygons) => (polygons.length === 1
    ? { type: "Polygon", coordinates: polygons[0].map(ring) }
    : { type: "MultiPolygon", coordinates: polygons.map((rings) => rings.map(ring)) });
  return {
    bounds: packed.bounds,
    outline: packed.outline.map(ring),
    holes: packed.holes.map(ring),
    zips: packed.zips.map((z) => ({ zip: z.zip, label: z.label, geometry: geometry(z.shape) })),
  };
}

const WORLD = [[-180, -85], [180, -85], [180, 85], [-180, 85], [-180, -85]];

/**
 * The area alerts cover (see unpackArea) as what the Alerts tab draws: the
 * outside to gray out, the border and its glow, the ZIP shapes, and a point for
 * each ZIP's label.
 */
export function areaSources(area) {
  const { holes } = area;
  const polygon = (rings) => ({ type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: rings } });
  const outline = collection([...area.outline, ...holes].map((ring) => ({
    type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: ring },
  })));
  return {
    "alert-mask": collection([polygon([WORLD, ...area.outline]), ...holes.map((ring) => polygon([ring]))]),
    "alert-outline": outline,
    "alert-outline-soft": outline,
    "alert-zips": collection(area.zips.map((z) => ({ type: "Feature", properties: { zip: z.zip }, geometry: z.geometry }))),
    "alert-zip-points": collection(area.zips.map((z) => point(z.label[0], z.label[1], { zip: z.zip }))),
  };
}

const eachPoint = (geometry, fn) => {
  const polygons = geometry.type === "Polygon" ? [geometry.coordinates] : geometry.coordinates;
  for (const rings of polygons) for (const [lon, lat] of rings[0]) fn(lon, lat);
};

/** Even-odd rule over all of a polygon's rings, so holes count as outside. */
function inPolygon(rings, lon, lat) {
  let inside = false;
  for (const ring of rings) {
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const [xi, yi] = ring[i];
      const [xj, yj] = ring[j];
      if (yi > lat !== yj > lat && lon < ((xj - xi) * (lat - yi)) / (yj - yi) + xi) inside = !inside;
    }
  }
  return inside;
}

/** Whether a place lies in a GeoJSON Polygon or MultiPolygon. */
const inShape = ({ type, coordinates }, lon, lat) => (
  (type === "Polygon" ? [coordinates] : coordinates).some((rings) => inPolygon(rings, lon, lat))
);

/** The covered ZIP code a place lies in, or null. */
export function zipAtPlace(area, lon, lat) {
  const [w, s, e, n] = area.bounds;
  if (lon < w || lon > e || lat < s || lat > n) return null;
  return area.zips.find((z) => inShape(z.geometry, lon, lat))?.zip ?? null;
}

/** The GEOID of the tract of `geojson` (every tract as one shape) that a place lies in, or null. */
export const tractAtPlace = (geojson, lon, lat) => (
  geojson?.features.find(({ geometry }) => geometry && inShape(geometry, lon, lat))?.properties.GEOID ?? null
);

/** west, south, east, north of one ZIP's shape, or null for a ZIP the area does not have. */
export function zipBounds(area, zip) {
  const z = area?.zips.find((v) => v.zip === zip);
  if (!z) return null;
  const b = [Infinity, Infinity, -Infinity, -Infinity];
  eachPoint(z.geometry, (lon, lat) => {
    b[0] = Math.min(b[0], lon); b[1] = Math.min(b[1], lat);
    b[2] = Math.max(b[2], lon); b[3] = Math.max(b[3], lat);
  });
  return b;
}
