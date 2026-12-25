/**
 * Everything the map draws, bottom to top, as one MapLibre style:
 *
 *   land, water, roads                            basemap.js
 *   tracts, tract and county borders
 *   PurpleAir dots: live ones, and the Sensors tab's gray ones
 *   place names                                   basemap.js
 *   live EPA dots
 *   alerts area: ZIP borders, gray outside, border (Alerts tab only)
 *   recommended sensors, alert sensors
 *
 * All layers exist from the start and stay; switching tabs only fades opacities
 * and swaps small point lists, so nothing has to be built while the map moves.
 */
import { basemapSource, BASEMAP_SOURCE, groundLayers, labelLayers } from "./basemap.js";
import { COUNTY_LAYER, TRACT_LAYER, TRACT_SOURCE, tractSource } from "./tractTiles.js";

export const FONT = ["Inter Semibold", "Inter", "system-ui"];
const INK = "#050810";
const ACCENT = "#38bdf8";

const byZoom = (...stops) => ["interpolate", ["linear"], ["zoom"], ...stops];
const state = (name) => ["boolean", ["feature-state", name], false];
const points = () => ({ type: "geojson", data: emptyCollection() });
const fade = (ms, delay = 0) => ({ duration: ms, delay });

export function emptyCollection() {
  return { type: "FeatureCollection", features: [] };
}

function tractLayers(tractColor) {
  const tract = (id, type, extra) => ({ id, type, source: TRACT_SOURCE, "source-layer": TRACT_LAYER, ...extra });
  return [
    tract("tract-fill", "fill", {
      paint: {
        "fill-color": tractColor,
        // Hidden until the colors are in, then faded in (see MapGL.jsx).
        "fill-opacity": 0,
        "fill-opacity-transition": fade(450),
        "fill-antialias": false, // tractBlend.js softens the edges between tracts
      },
    }),
    // A hairline between tracts. Laid out like "tract-outline" below, so that the
    // engine keeps one set of lines for both.
    tract("tract-line", "line", {
      layout: { "line-join": "round" },
      paint: {
        "line-color": INK,
        "line-width": 0.5,
        "line-opacity": 0,
        "line-opacity-transition": fade(450),
      },
    }),
    {
      id: "county-line",
      type: "line",
      source: TRACT_SOURCE,
      "source-layer": COUNTY_LAYER,
      layout: { "line-join": "round", "line-cap": "round" },
      paint: {
        "line-color": INK,
        "line-width": byZoom(4, 0.5, 7, 1, 11, 2),
        "line-opacity": 0,
        "line-opacity-transition": fade(450),
      },
    },
    // White outline of the tract under the pointer and of the selected one. The
    // layer holds every tract at width 0, so an outline appears at once; while
    // there is none its opacity is 0 and the graphics chip skips it.
    tract("tract-outline", "line", {
      layout: { "line-join": "round" },
      paint: {
        "line-color": ["case", state("selected"), "#ffffff", "rgba(255, 255, 255, 0.85)"],
        "line-width": ["case", state("selected"), 2.5, state("hover"), 1.8, 0],
        "line-opacity": 0,
        "line-opacity-transition": fade(90),
      },
    }),
  ];
}

export const COUNTY_LINE_OPACITY = byZoom(4, 0.35, 7, 0.5, 11, 0.65);
// Faint, and up close only: from farther away a city's hundreds of borders run
// together into a dark smudge that looks like data.
export const TRACT_LINE_OPACITY = byZoom(8, 0, 10, 0.13, 11, 0.2, 13, 0.28);

/** Layers of the Alerts tab, with the opacity each one fades to while it is open. */
export const AREA_OPACITY = {
  "zip-line": { "line-opacity": byZoom(8, 0.2, 10, 0.5) },
  "zip-hover": { "fill-opacity": ["case", state("hover"), 0.16, 0] },
  "zip-label": { "text-opacity": 1 },
  "area-dim": { "fill-opacity": 0.89 },
  "area-glow": { "line-opacity": 0.55 },
  "area-line": { "line-opacity": 1 },
  "zip-picked-glow": { "line-opacity": 0.6 },
  "zip-picked": { "line-opacity": 1 },
};

function areaLayers() {
  const hidden = (prop) => ({ [prop]: 0, [`${prop}-transition`]: fade(650) });
  return [
    {
      id: "zip-line", type: "line", source: "alert-zips", minzoom: 7,
      layout: { "line-join": "round" },
      paint: { "line-color": "#ffffff", "line-width": byZoom(8, 0.6, 12, 1.4), ...hidden("line-opacity") },
    },
    { id: "zip-hover", type: "fill", source: "alert-zips", paint: { "fill-color": "#ffffff", "fill-opacity": 0 } },
    // Everything outside the area, grayed out, place names included.
    { id: "area-dim", type: "fill", source: "alert-mask", paint: { "fill-color": "#24282f", "fill-antialias": false, ...hidden("fill-opacity") } },
    {
      // From a smoothed copy of the border: a glow that follows every kink looks frayed.
      id: "area-glow", type: "line", source: "alert-outline-soft",
      layout: { "line-join": "round", "line-cap": "round" },
      paint: { "line-color": ACCENT, "line-width": byZoom(6, 7, 10, 18), "line-blur": byZoom(6, 6, 10, 15), ...hidden("line-opacity") },
    },
    {
      id: "area-line", type: "line", source: "alert-outline",
      layout: { "line-join": "round" },
      paint: { "line-color": "#ffffff", "line-width": byZoom(6, 1.6, 10, 2.8), ...hidden("line-opacity") },
    },
    {
      id: "zip-picked-glow", type: "line", source: "alert-zips", filter: ["==", ["get", "zip"], ""],
      layout: { "line-join": "round" },
      paint: { "line-color": ACCENT, "line-width": 11, "line-blur": 8, ...hidden("line-opacity") },
    },
    {
      id: "zip-picked", type: "line", source: "alert-zips", filter: ["==", ["get", "zip"], ""],
      layout: { "line-join": "round" },
      paint: { "line-color": "#ffffff", "line-width": 2.6, ...hidden("line-opacity") },
    },
  ];
}

/** ZIP codes written inside the alerts area. Placed below the place names, which win a tie for space. */
function zipLabelLayer() {
  return {
    id: "zip-label", type: "symbol", source: "alert-zip-points", minzoom: 8.6,
    layout: {
      "text-field": ["get", "zip"], "text-font": FONT, "text-size": byZoom(9, 10, 12, 13),
      "text-letter-spacing": 0.03, "text-padding": 2,
    },
    paint: {
      "text-color": "#f8fafc", "text-halo-color": "rgba(5, 8, 16, 0.8)", "text-halo-width": 1.3,
      "text-opacity": 0, "text-opacity-transition": fade(650),
    },
  };
}

const dot = (id, source, paint, extra = {}) => ({ id, type: "circle", source, paint: { "circle-pitch-alignment": "map", ...paint }, ...extra });

/** Below the place names: in a big city there are enough of them to bury its name. */
function smallDotLayers() {
  return [
    // Highest readings last in the list, so they sit on top where dots overlap.
    dot("live-sensors", "live-sensors", {
      "circle-radius": byZoom(4, 2.4, 5.5, 3.2, 7, 4, 11, 5.5),
      "circle-color": ["get", "color"],
      "circle-stroke-color": "rgba(5, 8, 16, 0.85)",
      "circle-stroke-width": 1,
    }),
    dot("existing-sensors", "existing-sensors", {
      "circle-radius": byZoom(5, 2.6, 8, 3.2, 11, 4.5),
      "circle-color": "#9ca3af",
      "circle-opacity": 0.85,
    }),
  ];
}

const monitorLayer = () => dot("live-monitors", "live-monitors", {
  "circle-radius": byZoom(4, 4, 5.5, 5.5, 7, 6.5, 11, 8),
  "circle-color": ["get", "color"],
  "circle-stroke-color": "#ffffff",
  "circle-stroke-width": byZoom(4, 1.8, 5.5, 2.5),
});

function pickedDotLayers() {
  return [
    dot("recommended-glow", "recommended", {
      "circle-radius": ["case", ["get", "top"], 17, 14],
      "circle-color": ["case", ["get", "top"], "#fbbf24", ACCENT],
      "circle-blur": 0.9,
      "circle-opacity": 0.5,
    }),
    dot("recommended", "recommended", {
      "circle-radius": ["case", ["get", "top"], 9.5, 8],
      "circle-color": ["case", ["get", "top"], "#fbbf24", ACCENT],
      "circle-stroke-color": "#ffffff",
      "circle-stroke-width": 1.8,
    }),
    {
      id: "recommended-rank", type: "symbol", source: "recommended",
      layout: { "text-field": ["to-string", ["get", "rank"]], "text-font": FONT, "text-size": 10.5, "text-allow-overlap": true, "text-ignore-placement": true },
      paint: { "text-color": INK },
    },
    dot("alert-sensors-glow", "alert-sensors", { "circle-radius": 18, "circle-color": ACCENT, "circle-blur": 0.9, "circle-opacity": 0.55 }),
    dot("alert-sensors", "alert-sensors", {
      "circle-radius": 9, "circle-color": ACCENT, "circle-stroke-color": "#ffffff", "circle-stroke-width": 2.5,
    }),
  ];
}

/** Dot layers that answer to the pointer, top first. */
export const DOT_LAYERS = ["alert-sensors", "recommended", "live-monitors", "live-sensors"];

export function mapStyle({ lang, tractColor }) {
  const labels = labelLayers(lang);
  return {
    version: 8,
    sources: {
      [BASEMAP_SOURCE]: basemapSource,
      [TRACT_SOURCE]: tractSource,
      "alert-zips": { ...points(), promoteId: "zip", tolerance: 0.1 },
      "alert-zip-points": points(),
      "alert-mask": { ...points(), tolerance: 0.1 },
      "alert-outline": { ...points(), tolerance: 0.1 },
      "alert-outline-soft": { ...points(), tolerance: 6 },
      "live-sensors": points(),
      "live-monitors": points(),
      "existing-sensors": points(),
      recommended: points(),
      "alert-sensors": points(),
    },
    layers: [
      ...groundLayers(),
      ...tractLayers(tractColor),
      ...smallDotLayers(),
      zipLabelLayer(),
      ...labels,
      monitorLayer(),
      ...areaLayers(),
      ...pickedDotLayers(),
    ],
  };
}

export { FIRST_LABEL_LAYER } from "./basemap.js";
