/**
 * The census tract shapes for the Leaflet map (MapClassic.jsx): the whole
 * state in one GeoJSON file, 11 MB (2.8 MB gzipped).
 *
 * The site's own copy is asked first, because it answers even while the
 * backend is asleep. The backend is asked only when that copy is missing or
 * unusable. While neither has the shapes, both are asked again after a pause,
 * for as long as the map is open.
 *
 * startTractShapesLoad() does this without React, so the order, the pauses and
 * the clean stop are tested with fake timers (useTractShapes.test.js, run with
 * "cd frontend && npx vitest run"). The hook only passes what it reports on to
 * React state.
 */
import { useEffect, useRef, useState } from "react";

// API base: matches App.jsx convention.
const API_BASE = import.meta.env.VITE_API_URL || "";

/** Where the shapes are, in the order they are asked. Both serve the same bytes. */
export const SHAPE_URLS = Object.freeze([
  "/tracts/v1/tracts.json",
  `${API_BASE}/api/texas/tracts/geojson`,
]);
/**
 * The pause after each failed round, the last one repeating. A Render
 * free-tier cold start can take a few minutes, so back off quickly at first
 * and then settle at one round per minute, like the predictions (App.jsx).
 */
export const RETRY_DELAYS_MS = Object.freeze([2000, 5000, 15000, 30000, 60000]);
/** Failed rounds before the map stops saying "waking up" and says "error" (it keeps trying). */
export const ERROR_AFTER = 4;

/** True for shapes the map can draw, false for anything else a server may answer with. */
export function isTractCollection(data) {
  return data?.type === "FeatureCollection" && Array.isArray(data.features)
    && Boolean(data.features[0]?.geometry);
}

async function askFor(url, signal, fetchImpl) {
  const res = await (fetchImpl ? fetchImpl(url, { signal }) : fetch(url, { signal }));
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  // A static host can answer a missing file with a web page and status 200.
  // That is not JSON, so reading it fails, as it should for a missing file.
  const data = await res.json();
  if (!isTractCollection(data)) throw new Error("no tract geometry in the answer");
  return data;
}

/**
 * Asks for the shapes until they arrive. Reports {geojson, status} through
 * onState: "retrying" after a failed round, "error" from the ERROR_AFTER-th
 * failed round on, and "ready" with the shapes, once. Nothing is reported
 * before the first round ends; until then the shapes are "loading".
 *
 * Returns {askNow, stop}. askNow() skips the rest of a pause, for when the
 * backend is known to be awake; it does nothing while a request is under way
 * or once the shapes are here. stop() cancels everything: the request under
 * way is aborted, and there are no more requests or reports.
 */
export function startTractShapesLoad({ onState, fetchImpl }) {
  const ctrl = new AbortController();
  let failures = 0;
  let timer = null;
  let asking = false;
  let done = false;

  const askNow = async () => {
    if (asking || done || ctrl.signal.aborted) return;
    asking = true;
    clearTimeout(timer);
    let geojson = null;
    for (const url of SHAPE_URLS) {
      try {
        geojson = await askFor(url, ctrl.signal, fetchImpl);
        break;
      } catch (e) {
        if (ctrl.signal.aborted) return;
        console.warn(`Tract shapes not available from ${url}:`, e?.message);
      }
    }
    if (ctrl.signal.aborted) return;
    asking = false;
    if (geojson) {
      done = true;
      onState({ geojson, status: "ready" });
      return;
    }
    failures += 1;
    onState({ geojson: null, status: failures < ERROR_AFTER ? "retrying" : "error" });
    timer = setTimeout(askNow, RETRY_DELAYS_MS[Math.min(failures, RETRY_DELAYS_MS.length) - 1]);
  };

  askNow();
  return {
    askNow,
    stop() {
      ctrl.abort();
      clearTimeout(timer);
    },
  };
}

const LOADING = { geojson: null, status: "loading" };

/**
 * {geojson, status} for the map: the shapes when status is "ready"; until then
 * null, with "loading", "retrying" or "error".
 *
 * live: the backend has answered with live predictions. It is awake, so ask
 * again now instead of waiting out the pause.
 */
export default function useTractShapes({ live = false } = {}) {
  const [shapes, setShapes] = useState(LOADING);
  const loadRef = useRef(null);
  useEffect(() => {
    const load = startTractShapesLoad({ onState: setShapes });
    loadRef.current = load;
    return load.stop;
  }, []);
  useEffect(() => {
    if (live) loadRef.current?.askNow();
  }, [live]);
  return shapes;
}
