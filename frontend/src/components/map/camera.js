/**
 * Where the map looks and how it gets there. Zooms are MapLibre zooms, one less
 * than the Leaflet zooms the classic map uses (zoom 12 here is 13 there).
 */
import { TRACT_BOUNDS } from "./tractTiles.js";

export const TEXAS = TRACT_BOUNDS;
export const MAX_ZOOM = 14;
const LOWEST_ZOOM = 3;
// The middle of the screen stays inside this box, so Texas cannot be lost.
const CENTER_BOX = { west: -107.6, south: 25.2, east: -92.6, north: 37.2 };

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const mercY = (lat) => {
  const s = Math.sin((lat * Math.PI) / 180);
  return 0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI);
};

const latOf = (y) => (Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * 180) / Math.PI;

/** The zoom at which `bounds` just fits a map of the given size. */
export function fitZoom([west, south, east, north], width, height, padding = 0) {
  const p = typeof padding === "number" ? { top: padding, right: padding, bottom: padding, left: padding } : padding;
  const w = Math.max(1, width - p.left - p.right);
  const h = Math.max(1, height - p.top - p.bottom);
  const dx = ((east - west) / 360) * 512;
  const dy = (mercY(south) - mercY(north)) * 512;
  return Math.log2(Math.min(w / dx, h / dy));
}

// The Gulf coast, as fractions of the state's box from its northwest corner.
const COAST = [[0.99, 0.64], [0.81, 0.76], [0.71, 0.9], [0.73, 1]];
/** How far east Texas reaches at height `y` of its box, or anywhere south of it. */
function southReach(y) {
  if (y <= COAST[0][1]) return 1;
  for (let i = 1; i < COAST.length; i++) {
    const [x0, y0] = COAST[i - 1];
    const [x1, y1] = COAST[i];
    if (y <= y1) return x0 + ((x1 - x0) * (y - y0)) / (y1 - y0);
  }
  return 0;
}
/** How far east it reaches north of that height: only the Panhandle lies above the Red River. */
const northReach = (y) => (y <= 0 ? 0 : y < 0.18 ? 0.51 : 1);

// What lies over the map, measured from the map's corners: the search box (top
// right) and the legend with all its rows (bottom right; taller in the Alerts
// tab). For fingers, App.css makes the legend's rows taller. On a phone held
// upright, the search field takes the whole width beside the zoom buttons.
const SEARCH = { width: 386, height: 74 };
export const COVERS = {
  mouse: { search: SEARCH, legend: { width: 258, height: 301, inAlerts: 334 } },
  touch: { search: SEARCH, legend: { width: 258, height: 355, inAlerts: 388 } },
  phone: { search: { width: Infinity, height: 76 }, legend: null },
};
const matches = (query) => window.matchMedia?.(query).matches === true;

/** The two as they are now, or null: App.css folds them into buttons at the same window sizes. */
export function openCovers() {
  const { search, legend } = matches("(pointer: coarse)") ? COVERS.touch : COVERS.mouse;
  if (matches("(max-width: 559px), (max-width: 700px) and (min-height: 501px)")) return COVERS.phone;
  if (matches("(max-width: 700px), (max-height: 500px)")) return { search: null, legend: null };
  return { search, legend: matches("(max-width: 980px) and (max-height: 860px)") ? null : legend };
}

/**
 * The view of the whole state, {center: [lng, lat], zoom}: as large as fits
 * without the search box or the legend covering any of it. The state may move
 * for that, and get a little smaller; if it would have to get much smaller, a
 * corner of it stays covered.
 */
export function stateView(width, height, { search, legend }) {
  const margin = width < 600 ? 14 : 24;
  const [west, south, east, north] = TEXAS;
  const top = mercY(north);
  const boxW = (east - west) / 360;
  const boxH = mercY(south) - top;
  const largest = fitZoom(TEXAS, width, height, margin);
  const view = (zoom, x, y) => { // the state's box starts at x, y
    const px = 512 * 2 ** zoom;
    return { center: [west + ((width / 2 - x) / px) * 360, latOf(top + (height / 2 - y) / px)], zoom };
  };
  let zoom = largest;
  let x;
  let y;
  for (; zoom > largest - 0.7; zoom -= 0.02) {
    const w = boxW * 512 * 2 ** zoom;
    const h = boxH * 512 * 2 ** zoom;
    x = (width - w) / 2;
    y = (height - h) / 2;
    // In the middle if possible, or else as near to it as the two allow.
    for (let shift = 0; shift === 0 || shift <= y - margin; shift += 4) {
      for (const y1 of [y - shift, y + shift]) {
        const besideLegend = legend ? width - legend.width - southReach((height - legend.height - y1) / h) * w : x;
        const besideSearch = search && y1 < search.height ? width - search.width - northReach((search.height - y1) / h) * w : x;
        const x1 = Math.min(x, besideLegend, besideSearch);
        if (x1 >= Math.min(margin, x)) return view(zoom, x1, y1);
      }
    }
  }
  return view(zoom, Math.min(margin, x), y);
}

/**
 * Free space to leave around `bounds` so that nothing over the map covers it: the
 * view goes left of the search box, or below it and beside or above the legend,
 * whichever shows the place largest. Where none leaves much room, the legend may
 * cover a corner.
 */
export function clearPadding(bounds, width, height, { search, legend }) {
  // Below the search button or field; the zoom buttons then sit beside the place's corner.
  if (!search || search.width === Infinity) return { top: search?.height ?? 62, right: 14, bottom: 22, left: 14 };
  const zoom = (padding) => fitZoom(bounds, width, height, padding);
  const larger = (a, b) => (zoom(b) > zoom(a) ? b : a);
  const below = { top: search.height + 8, right: 24, bottom: 36, left: 72 };
  const beside = { ...below, top: 32, right: search.width + 10 };
  if (!legend) return larger(below, beside);
  const best = [
    { ...below, right: legend.width + 4 }, { ...below, bottom: legend.inAlerts + 8 },
  ].reduce(larger, beside);
  return zoom(best) > zoom(below) - 0.8 ? best : below;
}

/** clearPadding() for the map in the element `el`. */
export const paddingIn = (el, bounds) => clearPadding(bounds, el.clientWidth, el.clientHeight, openCovers());

/** Whether a point of the map (in pixels) can be seen: on screen, and not under the search box or the legend. */
export function inClearView(x, y, width, height, { search, legend }) {
  if (x < 24 || y < 24 || x > width - 24 || y > height - 24) return false;
  return !(search && x > width - search.width && y < search.height)
    && !(legend && x > width - legend.width && y > height - legend.inAlerts);
}

/** The furthest out the map goes: the whole state with some room around it. */
export function minZoomFor(width, height) {
  return clamp(fitZoom(TEXAS, width, height, 24) - 0.8, LOWEST_ZOOM, 6);
}

/** Keeps the view on Texas, for MapLibre's transformConstrain. */
export function keepOnTexas(getMinZoom) {
  return (lngLat, zoom) => ({
    center: new lngLat.constructor(
      clamp(lngLat.lng, CENTER_BOX.west, CENTER_BOX.east),
      clamp(lngLat.lat, CENTER_BOX.south, CENTER_BOX.north),
    ),
    zoom: clamp(zoom, getMinZoom(), MAX_ZOOM),
  });
}

/** Slow start, slow stop. */
export const easeInOut = (t) => (t < 0.5 ? 2 * t * t : 1 - ((2 - 2 * t) ** 2) / 2);

/**
 * How long a flight takes: longer for more zoom levels and more ground, so near
 * places feel quick and far ones stay easy to follow. `from` and `to` are
 * {lng, lat, zoom}; `width` is the map's width in pixels.
 */
export function flightMs(from, to, width) {
  const zooms = Math.abs(to.zoom - from.zoom);
  const px = 512 * 2 ** Math.min(from.zoom, to.zoom);
  const dx = ((to.lng - from.lng) / 360) * px;
  const dy = (mercY(to.lat) - mercY(from.lat)) * px;
  const screens = Math.hypot(dx, dy) / Math.max(1, width);
  return Math.round(clamp(550 + 230 * zooms + 420 * Math.log2(1 + screens), 550, 2600));
}
