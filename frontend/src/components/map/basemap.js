/**
 * Dark vector basemap: one style, two interchangeable tile hosts.
 *
 * Both hosts serve OpenStreetMap data in the OpenMapTiles schema, so the same
 * layers draw either one:
 *   first     Stadia Maps   (allowed by this site's address, no key; the host
 *                            the classic map uses too)
 *   fallback  OpenFreeMap   (no key, no quota)
 *
 * Land, water, park and road colors are the ones the map had before (Alidade
 * Smooth Dark), so a tract drawn at 70% over them keeps its color. No sprite or
 * glyph server: labels use the page's own font and the highway badge is drawn
 * in the browser.
 */

import { TEXAS_POLYGON } from "../../utils/texas.js";

export const BASEMAP_SOURCE = "basemap";
// Tract layers go directly under this one: above land and roads, below labels.
export const FIRST_LABEL_LAYER = "label-water-line";

const STADIA_TILES = ["https://tiles.stadiamaps.com/data/openmaptiles/{z}/{x}/{y}.pbf"];
const FIRST_HOST = STADIA_TILES[0].split("{")[0];
const FALLBACK_TILEJSON = "https://tiles.openfreemap.org/planet";

export const ATTRIBUTION = {
  stadia: [
    ["© Stadia Maps", "https://stadiamaps.com/attribution/"],
    ["© OpenMapTiles", "https://openmaptiles.org/"],
    ["© OpenStreetMap", "https://www.openstreetmap.org/copyright"],
  ],
  openfreemap: [
    ["OpenFreeMap", "https://openfreemap.org"],
    ["© OpenMapTiles", "https://www.openmaptiles.org/"],
    ["Data from OpenStreetMap", "https://www.openstreetmap.org/copyright"],
  ],
};

const LAND = "#333333";
const WATER = "#222222";
const BORDER = "hsla(353, 34%, 80%, 0.3)";

// MapLibre reads the weight or slant from the first name; the names after it are the real font families.
const FONT = ["Inter Semibold", "Inter", "system-ui"];
const FONT_ITALIC = ["Inter Medium Italic", "Inter", "system-ui"];

const TEXT = "#f8fafc";
const TEXT_SOFT = "#dbe3ec";
const HALO = "rgba(5, 8, 16, 0.86)";
const halo = (width) => ({ "text-halo-color": HALO, "text-halo-width": width, "text-halo-blur": 0.4 });

const cls = (...names) => ["match", ["get", "class"], names, true, false];
const isLine = ["match", ["geometry-type"], ["LineString", "MultiLineString"], true, false];
const isPoint = ["match", ["geometry-type"], ["Point", "MultiPoint"], true, false];
// Texas towns get their names in first where space is short (Laredo before Nuevo
// Laredo), and the places around the state stand back a little.
const IN_TEXAS = ["within", TEXAS_POLYGON];
const BY_RANK = ["coalesce", ["get", "rank"], 99];
const TEXAS_FIRST = ["+", BY_RANK, ["case", IN_TEXAS, 0, 100]];
const AROUND_TEXAS = ["case", IN_TEXAS, 1, 0.62];
const zoomTo = (base, ...stops) => ["interpolate", base === 1 ? ["linear"] : ["exponential", base], ["zoom"], ...stops];

/**
 * Label text. English keeps the local Latin-script name for towns, as today ("Chihuahua", not "Chihuahua City"),
 * and uses the English name for countries, states and seas. Spanish uses the Spanish name where there is one.
 */
export function nameExpression(lang, kind = "town") {
  const order = lang === "es" ? ["name:es", "name:latin", "name"]
    : kind === "region" ? ["name:en", "name:latin", "name"]
      : ["name:latin", "name:en", "name"];
  return ["coalesce", ...order.map((k) => ["get", k]), ""];
}

const LABEL_LAYERS = {
  "label-water-line": "region", "label-water": "region", "label-road": "town", "label-suburb": "town", "label-village": "town",
  "label-town": "town", "label-airport": "town", "label-city": "town", "label-state": "region", "label-country": "region",
};

const vector = (id, type, sourceLayer, extra) => ({ id, type, source: BASEMAP_SOURCE, "source-layer": sourceLayer, ...extra });

function groundLayers() {
  return [
    { id: "land", type: "background", paint: { "background-color": LAND } },
    vector("park", "fill", "park", { paint: { "fill-color": "hsla(109, 41%, 55%, 0.08)" } }),
    vector("wood", "fill", "landcover", {
      minzoom: 9, filter: ["any", cls("wood"), ["==", ["get", "subclass"], "park"]],
      paint: { "fill-color": "hsla(120, 23%, 58%, 0.1)", "fill-opacity": zoomTo(1, 9, 0, 12, 1), "fill-antialias": false },
    }),
    vector("water", "fill", "water", { paint: { "fill-color": WATER } }),
    vector("waterway", "line", "waterway", { paint: { "line-color": WATER, "line-width": 1 } }),
    vector("road-minor", "line", "transportation", {
      minzoom: 10, filter: ["all", isLine, cls("minor", "service", "track")],
      paint: { "line-color": "hsl(0, 0%, 32%)", "line-opacity": 0.9, "line-width": 1 },
    }),
    vector("road-major", "line", "transportation", {
      filter: ["all", isLine, cls("primary", "secondary", "tertiary", "trunk")],
      layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": "hsla(0, 0%, 32%, 0.7)", "line-width": zoomTo(1, 10, 1, 12, 2) },
    }),
    vector("motorway-casing", "line", "transportation", {
      minzoom: 6, filter: ["all", isLine, cls("motorway")],
      paint: { "line-color": "hsla(0, 0%, 30%, 0.8)", "line-width": zoomTo(1.4, 6, 3, 20, 30) },
    }),
    vector("motorway", "line", "transportation", {
      filter: ["all", isLine, cls("motorway")],
      layout: { "line-cap": "round", "line-join": "round" },
      paint: {
        "line-color": ["step", ["zoom"], "hsla(0, 0%, 35%, 0.53)", 6, "hsla(60, 1%, 16%, 0.9)"],
        "line-width": zoomTo(1.4, 4, 0.75, 5, 1.5, 6, 1.3, 20, 25),
      },
    }),
    vector("border-state", "line", "boundary", {
      filter: ["all", ["==", ["get", "admin_level"], 4], ["!=", ["get", "maritime"], 1]],
      layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": BORDER, "line-dasharray": [2, 2], "line-width": zoomTo(1.3, 3, 1, 22, 15) },
    }),
    vector("border-country", "line", "boundary", {
      filter: ["all", ["==", ["get", "admin_level"], 2], ["!=", ["get", "maritime"], 1]],
      layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": BORDER, "line-width": zoomTo(1.1, 3, 1, 22, 20) },
    }),
  ];
}

function labelLayers(lang) {
  const text = (kind) => nameExpression(lang, kind);
  return [
    vector("label-water-line", "symbol", "water_name", {
      filter: isLine,
      layout: { "symbol-placement": "line-center", "text-field": text("region"), "text-font": FONT_ITALIC, "text-size": zoomTo(1, 3, 12, 12, 15), "text-letter-spacing": 0.15 },
      paint: { "text-color": "#a9b4c2", ...halo(1.2) },
    }),
    vector("label-water", "symbol", "water_name", {
      filter: isPoint,
      layout: { "text-field": text("region"), "text-font": FONT_ITALIC, "text-size": zoomTo(1, 3, 12, 6, 16, 12, 15), "text-letter-spacing": 0.1, "text-max-width": 8 },
      paint: { "text-color": "#a9b4c2", ...halo(1.2) },
    }),
    vector("label-road", "symbol", "transportation_name", {
      minzoom: 11, filter: ["all", isLine, cls("motorway", "trunk", "primary", "secondary", "tertiary")],
      layout: { "symbol-placement": "line", "symbol-spacing": 350, "text-field": text("town"), "text-font": FONT, "text-size": 11.5, "text-max-angle": 30, "text-rotation-alignment": "map", "text-pitch-alignment": "viewport" },
      paint: { "text-color": TEXT_SOFT, ...halo(1.4) },
    }),
    vector("road-badge", "symbol", "transportation_name", {
      minzoom: 7,
      filter: ["all", isLine, ["<=", ["coalesce", ["get", "ref_length"], 99], 4],
        ["step", ["zoom"], ["==", ["get", "network"], "us-interstate"], 9, ["match", ["get", "network"], ["us-interstate", "us-highway", "us-state"], true, false]]],
      layout: {
        "symbol-placement": ["step", ["zoom"], "point", 9, "line"], "symbol-spacing": 420,
        "icon-image": "road-badge", "icon-text-fit": "both", "icon-text-fit-padding": [1, 3, 1, 3], "icon-rotation-alignment": "viewport",
        "text-field": ["get", "ref"], "text-font": FONT, "text-size": 9.5, "text-rotation-alignment": "viewport",
      },
      paint: { "text-color": TEXT },
    }),
    vector("label-suburb", "symbol", "place", {
      minzoom: 11, filter: cls("suburb", "neighbourhood", "quarter", "hamlet"),
      layout: { "text-field": text("town"), "text-font": FONT, "text-size": 11, "text-max-width": 7, "text-padding": 6, "symbol-sort-key": BY_RANK },
      paint: { "text-color": TEXT_SOFT, ...halo(1.4) },
    }),
    vector("label-village", "symbol", "place", {
      minzoom: 9, filter: cls("village"),
      layout: { "text-field": text("town"), "text-font": FONT, "text-size": zoomTo(1, 9, 10.5, 12, 12.5), "text-max-width": 8, "text-padding": 4, "symbol-sort-key": BY_RANK },
      paint: { "text-color": TEXT_SOFT, ...halo(1.5) },
    }),
    vector("label-airport", "symbol", "aerodrome_label", {
      minzoom: 10, filter: ["has", "iata"],
      layout: { "text-field": ["concat", text("town"), " (", ["get", "iata"], ")"], "text-font": FONT, "text-size": 11, "text-max-width": 9, "text-padding": 4 },
      paint: { "text-color": TEXT_SOFT, ...halo(1.4) },
    }),
    vector("label-town", "symbol", "place", {
      minzoom: 6, filter: cls("town"),
      layout: { "text-field": text("town"), "text-font": FONT, "text-size": zoomTo(1, 6, 11, 12, 14.5), "text-max-width": 8, "text-padding": 3, "symbol-sort-key": TEXAS_FIRST },
      paint: { "text-color": TEXT, "text-opacity": AROUND_TEXAS, ...halo(1.6) },
    }),
    vector("label-state", "symbol", "place", {
      maxzoom: 7, filter: cls("state"),
      layout: { "text-field": text("region"), "text-font": FONT, "text-size": zoomTo(1, 3, 10, 6, 12.5), "text-transform": "uppercase", "text-letter-spacing": 0.12, "text-max-width": 8 },
      paint: { "text-color": TEXT_SOFT, "text-opacity": 0.7, ...halo(1.4) },
    }),
    vector("label-city", "symbol", "place", {
      filter: cls("city"),
      layout: {
        "text-field": text("town"), "text-font": FONT, "text-max-width": 8, "text-padding": 3,
        "text-size": ["interpolate", ["linear"], ["zoom"], 3, ["match", ["get", "rank"], [0, 1, 2, 3], 12, 11], 7, ["match", ["get", "rank"], [0, 1, 2, 3], 16.5, 13.5], 12, ["match", ["get", "rank"], [0, 1, 2, 3], 23, 18]],
        "symbol-sort-key": TEXAS_FIRST,
      },
      paint: { "text-color": TEXT, "text-opacity": AROUND_TEXAS, ...halo(1.7) },
    }),
    vector("label-country", "symbol", "place", {
      maxzoom: 9, filter: cls("country"),
      layout: { "text-field": text("region"), "text-font": FONT, "text-size": zoomTo(1, 3, 13, 8, 20), "text-transform": "uppercase", "text-letter-spacing": 0.08, "text-padding": 10 },
      paint: { "text-color": TEXT, ...halo(1.6) },
    }),
  ];
}

export const basemapSource = { type: "vector", tiles: STADIA_TILES, minzoom: 0, maxzoom: 14 };
export { groundLayers, labelLayers };

/** Switches label language in place (no reload, no new tiles). */
export function setBasemapLanguage(map, lang) {
  for (const [id, kind] of Object.entries(LABEL_LAYERS)) {
    if (!map.getLayer(id)) continue;
    const text = nameExpression(lang, kind);
    map.setLayoutProperty(id, "text-field", id === "label-airport" ? ["concat", text, " (", ["get", "iata"], ")"] : text);
  }
}

/** The badge behind highway numbers: a small stretchable rounded box. Call on "styleimagemissing" or after "style.load". */
export function addRoadBadge(map) {
  if (map.hasImage("road-badge")) return;
  const r = 2, w = 24, h = 24;
  const canvas = document.createElement("canvas");
  canvas.width = w * r / 2; canvas.height = h * r / 2;
  const c = canvas.getContext("2d");
  c.beginPath(); c.roundRect(1, 1, canvas.width - 2, canvas.height - 2, 6);
  c.fillStyle = "rgba(15, 23, 42, 0.92)"; c.fill();
  c.lineWidth = 1.5; c.strokeStyle = "rgba(203, 213, 225, 0.75)"; c.stroke();
  map.addImage("road-badge", c.getImageData(0, 0, canvas.width, canvas.height), {
    pixelRatio: 2, stretchX: [[8, 16]], stretchY: [[8, 16]], content: [3, 3, 21, 21],
  });
}

/**
 * Switches to the fallback host when the first one fails. Only the tile address
 * changes, so tracts, dots, camera and selection stay as they are. Returns a
 * function that stops watching.
 *
 * What a failure looks like: a site Stadia does not know gets 401 for every
 * tile; out of credits it is 429. Neither fixes itself within a visit, so one
 * is enough. Anything else needs a few in a row. A host that never answers
 * raises no error at all, hence the timer. It runs from the first tile that is
 * asked for: a page in a background tab, or a frame further down another site's
 * page, asks for none until it is seen. `busy` tells a slow connection from a
 * silent host: whether the map's other tiles are still on their way too.
 */
export function watchBasemap(map, onSwitch, { errorsInARow = 4, timeoutMs = 9000, busy = () => false } = {}) {
  let streak = 0;
  let switched = false;
  let timer = 0;
  let frame = 0;
  const online = () => typeof navigator === "undefined" || navigator.onLine !== false;
  const stop = () => {
    clearTimeout(timer);
    cancelAnimationFrame(frame);
    map.off("error", onError);
    map.off("sourcedata", onData);
    map.setTransformRequest(null);
  };
  const go = async () => {
    if (switched || !online()) return;
    switched = true;
    stop();
    try {
      const res = await fetch(FALLBACK_TILEJSON);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const { tiles } = await res.json();
      const source = map.getSource(BASEMAP_SOURCE);
      source.tiles = tiles; // for every tile asked for from here on
      // The engine never asks again for a tile it is still waiting for, so those are given up first.
      if (!map.isSourceLoaded(BASEMAP_SOURCE)) map.style.tileManagers[BASEMAP_SOURCE].clearTiles();
      source.setTiles(tiles);
      onSwitch?.();
    } catch (e) {
      console.warn("Fallback basemap unavailable:", e?.message);
    }
  };
  function onError(e) {
    if (e.sourceId !== BASEMAP_SOURCE) return;
    const status = e.error?.status;
    if (status === 401 || status === 403 || status === 429) { go(); return; }
    streak += 1;
    if (streak >= errorsInARow) go();
  }
  function onData(e) {
    if (e.sourceId === BASEMAP_SOURCE && e.tile?.state === "loaded") {
      streak = 0;
      clearTimeout(timer);
    }
  }
  map.on("error", onError);
  map.on("sourcedata", onData);
  const startClock = () => {
    timer = setTimeout(() => {
      if (document.hidden) frame = requestAnimationFrame(startClock); // once it is seen again
      else if (busy()) startClock();
      else go();
    }, timeoutMs);
  };
  // The engine calls this just before each request; it is only listened to, nothing is changed.
  map.setTransformRequest((url) => {
    if (!url.startsWith(FIRST_HOST)) return;
    map.setTransformRequest(null);
    startClock();
  });
  return stop;
}
