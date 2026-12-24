/**
 * The map's two live dot layers, for both map engines: EPA AirNow monitors and
 * PurpleAir sensors (GET /api/live/sensors), their on/off switches, and how
 * many monitors report inside Texas.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { inTexas, isTexasMonitor } from "../../utils/texas.js";
import { isNum } from "./tips.js";

// API base: matches App.jsx convention.
const API_BASE = import.meta.env.VITE_API_URL || "";
const LAYERS_KEY = "ssi_map_layers";
const DEFAULT_LAYERS = { monitors: true, sensors: false };

function readLayerPrefs() {
  try {
    const v = JSON.parse(localStorage.getItem(LAYERS_KEY) || "null");
    if (v && typeof v === "object") {
      return { monitors: v.monitors !== false, sensors: v.sensors === true };
    }
  } catch (_) {}
  return DEFAULT_LAYERS;
}

const hasReading = (d) => isNum(d?.lat) && isNum(d?.lon) && isNum(d?.pm25);

export default function useLiveLayers({ generatedAt, liveLayersSupported, activeTab }) {
  // Toggle state persists per browser.
  const [layers, setLayers] = useState(readLayerPrefs);
  useEffect(() => {
    try { localStorage.setItem(LAYERS_KEY, JSON.stringify(layers)); } catch (_) {}
  }, [layers]);
  const toggleLayer = useCallback((name) => {
    setLayers((prev) => ({ ...prev, [name]: !prev[name] }));
  }, []);

  const [data, setData] = useState(null);
  // "idle" until the first fetch, then "ok" or "error". On error both toggles
  // hide; the next prediction batch tries again.
  const [status, setStatus] = useState("idle");
  const fetchedForRef = useRef(null);
  const anyLayerOn = layers.monitors || layers.sensors;

  // Fetched only while a layer is on, and again whenever a new prediction
  // batch lands (the dots belong to that batch). liveLayersSupported is false
  // for a backend without the endpoint, so it is never probed there.
  useEffect(() => {
    if (!liveLayersSupported || !generatedAt || !anyLayerOn) return;
    if (fetchedForRef.current === generatedAt) return;
    fetchedForRef.current = generatedAt;
    const ctrl = new AbortController();
    let settled = false;
    (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/live/sensors`, { signal: ctrl.signal });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const body = await res.json();
        if (!body || typeof body !== "object") throw new Error("bad payload");
        setData(body);
        setStatus("ok");
      } catch (e) {
        if (e?.name !== "AbortError") setStatus("error");
      } finally {
        settled = true;
      }
    })();
    return () => {
      // Cancelled before it finished (layers switched off, new batch): forget
      // it so the next run fetches again.
      if (!settled && fetchedForRef.current === generatedAt) fetchedForRef.current = null;
      ctrl.abort();
    };
  }, [liveLayersSupported, generatedAt, anyLayerOn]);

  // Both feeds cover a box around Texas that reaches into neighboring states
  // and Mexico (the model and the calibration get every reading in it); only
  // the dots inside Texas are drawn. Highest sensor readings come last, so they
  // sit on top where dots overlap.
  const sensors = useMemo(
    () => (data?.purpleair?.sensors || [])
      .filter((s) => hasReading(s) && inTexas(s.lat, s.lon))
      .sort((a, b) => a.pm25 - b.pm25),
    [data]
  );
  const allMonitors = useMemo(() => (data?.monitors?.monitors || []).filter(hasReading), [data]);
  const monitors = useMemo(() => allMonitors.filter(isTexasMonitor), [allMonitors]);

  // The Sensors tab has its own sensor dots; keep that view uncluttered, and
  // hide the toggles there too, since they would have no visible effect.
  const togglesVisible = liveLayersSupported && status !== "error" && activeTab !== "quantum";
  const drawn = togglesVisible && status === "ok";

  return {
    layers,
    toggleLayer,
    togglesVisible,
    calibrated: data?.calibration_applied === true,
    sensors: drawn && layers.sensors ? sensors : null,
    monitors: drawn && layers.monitors ? monitors : null,
    // EPA monitors reporting inside Texas, for the legend's note when they are
    // few although the feed itself works (Texas's state monitors missing from
    // EPA's AirNow feed). null while there is no data, or no monitor at all
    // reported (an outage, which the note must not blame on Texas).
    texasMonitorCount: allMonitors.length ? monitors.length : null,
  };
}
