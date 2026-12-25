import { useEffect, useLayoutEffect, useState, useCallback, useRef, useMemo, createContext, Suspense } from "react";
import { flushSync } from "react-dom";
import MapView from "./components/MapView.jsx";
import { warmAlertsArea } from "./components/map/MapGL.jsx";
import { preloadAlertsArea } from "./components/map/alertsArea.js";
import SidePanel from "./components/SidePanel.jsx";
import SidebarHeader from "./components/SidebarHeader.jsx";
import SearchBar from "./components/SearchBar.jsx";
import { SearchIcon } from "./components/SearchIcons.jsx";
import { lazyPart, LoadGuard } from "./components/LoadGuard.jsx";
import { findNearestTract } from "./utils/geo.js";
import { tractAt } from "./components/map/tractAt.js";
import { linkedLang, t, translateCategory } from "./i18n.js";
import { useDismiss } from "./utils/useDismiss.js";
import { ignoreNextPress } from "./utils/ignoreNextPress.js";
import { tractNumber } from "./components/map/tractTiles.js";

// Code-split the heavy / less-used tabs so the initial bundle stays small.
const SensorPlacement = lazyPart(() => import("./components/SensorPlacement.jsx"));
const AirQualityGuide = lazyPart(() => import("./components/AirQualityGuide.jsx"));
const AlertsTab = lazyPart(() => import("./components/alerts/AlertsTab.jsx"));

const ignore = () => {};
const SHEET = "(max-width: 700px), (max-height: 500px)"; // App.css: here the open search box fills the screen
const preloadSensorPlacement = () => import("./components/SensorPlacement.jsx").catch(ignore);
const preloadAirQualityGuide = () => import("./components/AirQualityGuide.jsx").catch(ignore);
// The map flies to the covered area when this tab opens; both get a head start.
const preloadAlertsTab = () => {
  import("./components/alerts/AlertsTab.jsx").catch(ignore);
  warmAlertsArea();
};
const ALERTS_PRELOAD_AFTER_MS = 4000;

// Links into Shared Skies Alerts (?tab=alerts, optionally &zip=75212, or
// ?replay=<event_id>) open the Alerts tab; the tab keeps those parameters in
// step with what it shows and removes them when another tab opens.
function initialTab() {
  try {
    const params = new URLSearchParams(window.location.search);
    if (params.get("tab") === "alerts" || params.get("replay")) return "alerts";
  } catch (e) {}
  return "map";
}

// API base URL: in production set VITE_API_URL=https://your-backend.onrender.com
// In dev, leave empty so /api/... uses the Vite proxy to localhost:8000
const API_BASE = import.meta.env.VITE_API_URL || "";
// The backend refreshes PurpleAir every PURPLEAIR_CACHE_TTL_MIN (15 min by
// default) and recomputes predictions right after, on its own schedule. Polling
// every 5 min shows each new batch within ~5 min; unchanged polls are cheap
// because the response carries an ETag and the browser revalidates with a 304.
const POLL_MS = 5 * 60 * 1000;
// A Render free-tier cold start (boot, model load, first compute) can take a
// few minutes, so back off quickly at first and then settle at one attempt
// per minute.
const RETRY_DELAYS_MS = [2000, 5000, 15000, 30000, 60000];
// Failures in a row, with nothing to draw, after which the map says that it could not load.
const UNREACHABLE_AFTER = 4;
const retryDelay = (attempt) => RETRY_DELAYS_MS[Math.min(attempt, RETRY_DELAYS_MS.length - 1)];
// While the backend is waking up, the map is drawn from a saved copy of the
// predictions instead of a loading screen (the tract shapes come with the site
// itself). .github/workflows/map-snapshot.yml keeps the copy current; live
// predictions replace it as soon as the backend answers.
const SAVED_PREDICTIONS_URL =
  "https://raw.githubusercontent.com/saketh-c/shared-skies-live-map/map-snapshot/predictions.json";
// An awake backend starts answering in well under a second.
const SAVED_COPY_AFTER_MS = 1800;
// The first sensor-placement solve after a cold start can outlast the gateway.
const QUANTUM_RETRY_DELAYS_MS = [5000, 15000, 30000];
const VISIT_KEY = "ssi_visit_sent";
// How long a searched place waits for the exact tract shapes before the nearest tract is shown instead.
const TRACT_PATIENCE_MS = 1500;
// Zoomed in this far, the map shows one region: a search then puts places there first.
const REGION_ZOOM = 8;
const NO_TRACTS = [];
const TABS = ["map", "quantum", "guide", "alerts"]; // in the order shown

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

export const LanguageContext = createContext({ lang: "en", setLang: () => {} });

function TabFallback() {
  return (
    <div className="loading-wrap" aria-busy="true" aria-live="polite">
      <div className="sk-row">
        <div className="skeleton sk-h" style={{ width: "60%" }} />
        <div className="skeleton sk-h" style={{ width: "40%", height: 10 }} />
      </div>
      <div className="skeleton sk-card" style={{ marginTop: 14 }} />
      <div className="skeleton sk-card" />
      <div className="skeleton sk-card" />
    </div>
  );
}

export default function App() {
  const [predictions, setPredictions] = useState(null);
  // True while `predictions` is the saved copy rather than live data.
  const [showingSaved, setShowingSaved] = useState(false);
  // Store only the geoid; the tract itself is derived from the latest
  // predictions so a background refresh updates the open tract too.
  const [selectedGeoid, setSelectedGeoid] = useState(null);
  const [localWeather, setLocalWeather] = useState(null); // { geoid, weather }
  const [weatherLoading, setWeatherLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState(null);
  const [unreachable, setUnreachable] = useState(false);
  const [activeTab, setActiveTab] = useState(initialTab);
  // A ZIP code's sensors shown on the map from the Alerts tab
  // ({zip, sensors, bbox, ...}); cleared when the map tab is left.
  const [alertHighlight, setAlertHighlight] = useState(null);
  // The ZIP code looked up in the Alerts tab, outlined on the map, and the last
  // one clicked on the map, which the tab then looks up ({zip, n}).
  const [alertZip, setAlertZip] = useState(null);
  const [pickedZip, setPickedZip] = useState(null);
  const mapTabRef = useRef(null);
  const sidebarRef = useRef(null);
  const [searchMarker, setSearchMarker] = useState(null); // {lat, lon, bounds?, label?, pin?}
  const [searchExpanded, setSearchExpanded] = useState(false); // small screens: the search box is open
  const [searchedTract, setSearchedTract] = useState(null); // {label, geoid}: what the last search opened, for screen readers
  const [panelTall, setPanelTall] = useState(false); // phones: the panel fills the screen
  const [visitCount, setVisitCount] = useState(null);

  const predictionsRef = useRef(null);
  const predTimerRef = useRef(null);
  const predAttemptRef = useRef(0);
  const predInFlightRef = useRef(false);
  const lastFetchRef = useRef(0); // client time of the last successful poll
  const liveRespondedRef = useRef(false); // the backend has started sending predictions
  const liveLoadedRef = useRef(false);
  const savedCopyRef = useRef("idle"); // idle -> loading -> done (once per page load)
  const weatherCtrlRef = useRef(null);
  const pendingSearchRef = useRef(null);
  const picksRef = useRef(0); // counts tract picks and clicks on tabs, so that a slow search cannot override a later click
  const viewRef = useRef(null); // set by the map: () => {lat, lon, zoom} of its middle, from the classic map also {tractAt}
  const visitStateRef = useRef("idle");

  // Quantum sensor placement state
  const [quantumData, setQuantumData] = useState(null);
  const [quantumLoading, setQuantumLoading] = useState(false);
  const [quantumError, setQuantumError] = useState(null);
  const [quantumSensors, setQuantumSensors] = useState(null);
  const [existingSensors, setExistingSensors] = useState(null);

  // Language (persisted). A link can name it: the Spanish alert emails open the site with &lang=es.
  const [lang, setLang] = useState(() => {
    const linked = linkedLang(window.location.search);
    if (linked) return linked;
    try { return localStorage.getItem("ssi_lang") || "en"; } catch (e) { return "en"; }
  });
  const langCtx = useMemo(() => ({ lang, setLang }), [lang]);

  useEffect(() => {
    try { localStorage.setItem("ssi_lang", lang); } catch (e) {}
    // Screen readers and hyphenation follow the page language.
    document.documentElement.lang = lang;
  }, [lang]);

  useEffect(() => { predictionsRef.current = predictions; }, [predictions]);

  // Draws the map from the saved copy when the backend is slow to answer or
  // failing. Runs at most once per page load; the live requests keep retrying
  // meanwhile, and whatever live data arrives wins.
  const loadSavedCopy = useCallback(async () => {
    if (savedCopyRef.current !== "idle" || liveRespondedRef.current) return;
    savedCopyRef.current = "loading";
    try {
      const res = await fetch(SAVED_PREDICTIONS_URL);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (data?.tracts?.length > 0 && data.generated_at && !liveLoadedRef.current) {
        setPredictions(data);
        setShowingSaved(true);
      }
    } catch (e) {
      console.warn("Saved map copy unavailable:", e?.message);
    }
    savedCopyRef.current = "done";
  }, []);

  const fetchPredictions = useCallback(async () => {
    if (predInFlightRef.current) return;
    predInFlightRef.current = true;
    clearTimeout(predTimerRef.current);
    setRefreshing(true);
    let ok = false;
    try {
      const res = await fetch(`${API_BASE}/api/texas/predictions`);
      if (!res.ok) throw new Error(`API error ${res.status}`);
      // The server is awake and sending; the saved copy isn't needed.
      liveRespondedRef.current = true;
      const data = await res.json();
      ok = true;
      liveLoadedRef.current = true;
      lastFetchRef.current = Date.now();
      predAttemptRef.current = 0;
      // Most polls return the batch we already have; keeping the old object
      // avoids recoloring every tract for nothing. A saved copy of the same
      // batch is the same data.
      setPredictions((prev) => (prev && prev.generated_at === data.generated_at ? prev : data));
      setShowingSaved(false);
      setError(null);
      setUnreachable(false);
    } catch (e) {
      console.error("Failed to fetch predictions:", e);
      if (!liveLoadedRef.current) liveRespondedRef.current = false;
      predAttemptRef.current += 1;
      setError(e.message);
      setUnreachable(predAttemptRef.current >= UNREACHABLE_AFTER);
      if (!liveLoadedRef.current) loadSavedCopy();
    } finally {
      predInFlightRef.current = false;
      setRefreshing(false);
    }
    // Hidden tabs don't poll; the visibilitychange handler resumes.
    if (!document.hidden) {
      predTimerRef.current = setTimeout(
        fetchPredictions,
        ok ? POLL_MS : retryDelay(predAttemptRef.current - 1),
      );
    }
  }, [loadSavedCopy]);

  useEffect(() => {
    fetchPredictions();
    const savedCopyTimer = setTimeout(loadSavedCopy, SAVED_COPY_AFTER_MS);
    const onVisibility = () => {
      clearTimeout(predTimerRef.current);
      if (document.hidden) return;
      const age = Date.now() - lastFetchRef.current;
      if (!lastFetchRef.current || age >= POLL_MS) fetchPredictions();
      else predTimerRef.current = setTimeout(fetchPredictions, POLL_MS - age);
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      clearTimeout(predTimerRef.current);
      clearTimeout(savedCopyTimer);
    };
  }, [fetchPredictions, loadSavedCopy]);

  // Count a visit at most once per browser session; later loads in the same
  // session only read the total. Re-tried once live predictions arrive (the
  // saved copy says nothing about the server), in case the first attempt hit a
  // sleeping server.
  const predictionsLoaded = predictions != null;
  const liveLoaded = predictionsLoaded && !showingSaved;
  useEffect(() => {
    if (visitStateRef.current !== "idle") return;
    visitStateRef.current = "inflight";
    let alreadySent = false;
    try { alreadySent = sessionStorage.getItem(VISIT_KEY) === "1"; } catch (e) {}
    (async () => {
      try {
        const res = alreadySent
          ? await fetch(`${API_BASE}/api/metrics`)
          : await fetch(`${API_BASE}/api/visit`, { method: "POST" });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        if (!alreadySent) {
          try { sessionStorage.setItem(VISIT_KEY, "1"); } catch (e) {}
        }
        if (typeof data?.visits === "number") setVisitCount(data.visits);
        visitStateRef.current = "done";
      } catch (e) {
        console.warn("Failed to record visit:", e.message);
        visitStateRef.current = "idle";
      }
    })();
  }, [liveLoaded]);

  // Once the page has settled, fetch what the Alerts tab needs in a quiet moment:
  // a phone gives no warning before a tap, and the map's flight starts with it.
  useEffect(() => {
    if (!predictionsLoaded || navigator.connection?.saveData) return undefined;
    const timer = setTimeout(() => {
      const whenIdle = window.requestIdleCallback ?? ((fn) => fn());
      whenIdle(() => {
        import("./components/alerts/AlertsTab.jsx").catch(ignore);
        preloadAlertsArea();
      });
    }, ALERTS_PRELOAD_AFTER_MS);
    return () => clearTimeout(timer);
  }, [predictionsLoaded]);

  const tractsByGeoid = useMemo(() => {
    const m = new Map();
    predictions?.tracts?.forEach((tr) => m.set(tr.geoid, tr));
    return m;
  }, [predictions]);
  const selectedTract = selectedGeoid ? tractsByGeoid.get(selectedGeoid) ?? null : null;

  const handleTractSelect = useCallback(async (geoid, byVisitor = true) => {
    if (!predictionsRef.current?.tracts?.some((tr) => tr.geoid === geoid)) return;

    if (byVisitor) picksRef.current++; // not the tract that a search opens by itself
    // Only the newest request may write weather or clear the loading badge,
    // so a slow response for an earlier click can't land on this tract.
    weatherCtrlRef.current?.abort();
    const ctrl = new AbortController();
    weatherCtrlRef.current = ctrl;

    setSelectedGeoid(geoid);
    setLocalWeather(null);
    setWeatherLoading(true);
    try {
      const res = await fetch(`${API_BASE}/api/tract/${geoid}`, { signal: ctrl.signal });
      if (res.ok) {
        const data = await res.json();
        if (weatherCtrlRef.current === ctrl) setLocalWeather({ geoid, weather: data.weather });
      }
    } catch (e) {
      if (e.name !== "AbortError") console.error("Failed to fetch local weather:", e);
    } finally {
      if (weatherCtrlRef.current === ctrl) {
        weatherCtrlRef.current = null;
        setWeatherLoading(false);
      }
    }
  }, []);

  const handleDeselect = useCallback(() => {
    picksRef.current++;
    weatherCtrlRef.current?.abort();
    weatherCtrlRef.current = null;
    setSelectedGeoid(null);
    setLocalWeather(null);
    setWeatherLoading(false);
  }, []);

  // "Back to all of Texas": the panel, the pin of a search, and the map.
  const [homeAsks, setHomeAsks] = useState(0);
  const backToTexas = useCallback(() => {
    handleDeselect();
    setSearchMarker(null);
    setHomeAsks((n) => n + 1);
  }, [handleDeselect]);

  const fetchQuantumData = useCallback(async () => {
    setQuantumLoading(true);
    setQuantumError(null);
    for (let attempt = 0; ; attempt++) {
      try {
        const res = await fetch(`${API_BASE}/api/quantum/sensor-placement`);
        if (!res.ok) {
          const err = new Error(`API error ${res.status}`);
          err.retryable = res.status >= 500;
          throw err;
        }
        const data = await res.json();
        setQuantumData(data);
        if (data?.methods?.quantum_annealing?.selected_tracts) {
          setQuantumSensors(data.methods.quantum_annealing.selected_tracts);
        }
        if (Array.isArray(data?.existing_sensors)) setExistingSensors(data.existing_sensors);
        break;
      } catch (e) {
        // Network errors (no .retryable) are usually the server waking up.
        if (e.retryable !== false && attempt < QUANTUM_RETRY_DELAYS_MS.length) {
          await sleep(QUANTUM_RETRY_DELAYS_MS[attempt]);
          continue;
        }
        console.error("Failed to fetch quantum data:", e);
        setQuantumError(e.message);
        break;
      }
    }
    setQuantumLoading(false);
  }, []);

  const handleTabChange = useCallback((tab, byVisitor = true) => {
    if (byVisitor) picksRef.current++; // a search that changes the tab itself goes on
    setActiveTab(tab);
    setPanelTall(false);
    if (tab !== "map") setAlertHighlight(null);
    if (tab !== "alerts") setPickedZip(null);
    if (tab === "quantum" && !quantumData && !quantumLoading) fetchQuantumData();
  }, [quantumData, quantumLoading, fetchQuantumData]);

  // "Show sensors on map" in the Alerts tab: switch to the map with that ZIP
  // code's sensors highlighted. Focus goes to the Map tab, since the button
  // that had it disappears with the Alerts tab.
  const handleShowAlertSensors = useCallback((highlight) => {
    if (!highlight) return;
    handleDeselect(); // the panel would go on showing a tract from another place
    setAlertHighlight(highlight);
    handleTabChange("map");
    mapTabRef.current?.focus();
  }, [handleTabChange, handleDeselect]);

  // Every tab starts at its top, and so does a tract picked on the Map tab. The
  // Sensors list keeps its place while its rows are tried one by one.
  const panelView = activeTab === "map" ? `map ${selectedGeoid ?? ""}` : activeTab;
  useLayoutEffect(() => {
    const toTop = () => sidebarRef.current?.scrollTo({ top: 0, behavior: "instant" });
    toTop();
    const again = requestAnimationFrame(toTop); // ends a smooth scroll that was still running
    return () => cancelAnimationFrame(again);
  }, [panelView]);

  const closeSearch = useCallback(() => {
    flushSync(() => setSearchExpanded(false));
    document.querySelector(".mobile-search-toggle")?.focus();
  }, []);
  // On small screens the open search box closes when anything else is touched, or with Escape.
  useDismiss(searchExpanded, ".map-search-overlay", ".mobile-search-toggle", setSearchExpanded);
  // There it is like a page of its own: nothing behind it can be reached, and the browser's back button closes it.
  useLayoutEffect(() => {
    if (!searchExpanded) return undefined;
    const behind = [...document.querySelectorAll(".sidebar, .map-wrapper > :not(.map-search-overlay)")];
    behind.forEach((el) => { el.inert = true; });
    return () => behind.forEach((el) => { el.inert = false; });
  }, [searchExpanded]);
  useEffect(() => {
    if (!searchExpanded) return undefined;
    const small = window.matchMedia(SHEET);
    const onResize = () => { if (!small.matches) setSearchExpanded(false); };
    window.history.pushState({ ...window.history.state, search: true }, "");
    window.addEventListener("popstate", closeSearch);
    small.addEventListener("change", onResize);
    return () => {
      window.removeEventListener("popstate", closeSearch);
      small.removeEventListener("change", onResize);
      if (window.history.state?.search) window.history.back();
    };
  }, [searchExpanded, closeSearch]);

  const clearAlertHighlight = useCallback(() => setAlertHighlight(null), []);
  const handleAlertZipPick = useCallback((zip) => {
    setPickedZip((prev) => ({ zip, n: (prev?.n ?? 0) + 1 }));
  }, []);

  // A searched place that alerts don't cover: the Map tab has its value.
  const leaveAlerts = useCallback(() => handleTabChange("map", false), [handleTabChange]);

  const handleViewSensor = useCallback((sensor) => {
    if (sensor?.lat && sensor?.lon) {
      setPanelTall(false);
      setSearchMarker({ lat: sensor.lat, lon: sensor.lon, pin: false }); // it has its numbered dot
      handleTractSelect(sensor.geoid);
    }
  }, [handleTractSelect]);

  // Opens the tract that a searched place lies in. The nearest center, which
  // belongs to a neighboring tract for one address in four, is only for when the
  // shapes don't arrive.
  const selectTractAt = useCallback(async ({ lat, lon, geoid, label }) => {
    const picks = picksRef.current;
    const lookup = Promise.resolve(geoid ?? viewRef.current?.().tractAt?.(lat, lon) ?? tractAt(lat, lon).catch(() => null));
    const inTime = await Promise.race([lookup, sleep(TRACT_PATIENCE_MS)]);
    if (picks !== picksRef.current) return;
    const tracts = predictionsRef.current?.tracts;
    const select = (tr) => { handleTractSelect(tr.geoid, false); setSearchedTract({ label, geoid: tr.geoid }); };
    const holds = (exact) => tracts?.find((tr) => tr.geoid === exact);
    const first = holds(inTime) ?? findNearestTract(lat, lon, tracts);
    if (!first) return;
    select(first);
    if (inTime !== undefined) return;
    // The shapes are only late: once they are here, the right tract replaces the nearest one, unless another was picked.
    const right = holds(await lookup);
    if (right && right !== first && picks === picksRef.current) select(right);
  }, [handleTractSelect]);

  // Returns "ok", or "pending" when predictions haven't loaded yet: the map
  // still flies to the place and the tract is selected once data arrives.
  const handleSearch = useCallback((place) => {
    picksRef.current++;
    setSearchMarker(place);
    setSearchExpanded(false);
    if (activeTab === "guide") handleTabChange("map", false); // the guide has no place for the answer
    if (!predictionsRef.current?.tracts?.length) {
      pendingSearchRef.current = place;
      return "pending";
    }
    pendingSearchRef.current = null;
    selectTractAt(place);
    return "ok";
  }, [selectTractAt, activeTab, handleTabChange]);

  // The box was emptied: the pin goes, what the panel shows stays.
  const clearSearch = useCallback(() => {
    picksRef.current++;
    pendingSearchRef.current = null;
    setSearchMarker(null);
  }, []);
  const nearby = useCallback(() => {
    const view = viewRef.current?.();
    return view?.zoom >= REGION_ZOOM ? view : null;
  }, []);

  useEffect(() => {
    if (!predictions?.tracts?.length || !pendingSearchRef.current) return;
    const place = pendingSearchRef.current;
    pendingSearchRef.current = null;
    selectTractAt(place);
  }, [predictions, selectTractAt]);

  // One Tab stop for the four tabs; the arrow keys move between them.
  const onTabKey = (e) => {
    const i = TABS.indexOf(activeTab);
    const n = TABS.length;
    const next = { ArrowRight: TABS[(i + 1) % n], ArrowLeft: TABS[(i + n - 1) % n], Home: TABS[0], End: TABS[n - 1] }[e.key];
    if (!next) return;
    e.preventDefault();
    handleTabChange(next);
    e.currentTarget.children[TABS.indexOf(next)].focus();
  };

  const openSearch = (e) => {
    // Drawn at once, so that the field can take the focus inside the tap: iPhones open the keyboard only then.
    flushSync(() => setSearchExpanded(true));
    const field = document.querySelector(".map-search-overlay.expanded input");
    field?.focus();
    field?.select(); // the next search is typed over the last one
    if (e.detail) ignoreNextPress();
  };

  const localWeatherForTract =
    localWeather && localWeather.geoid === selectedGeoid ? localWeather.weather : null;

  const sensorMarkersForMap = activeTab === "quantum" ? quantumSensors : null;
  // A backend that calibrates to EPA monitors also serves /api/live/sensors;
  // an older one has neither, and the map then never requests the endpoint.
  // Not while the saved copy is up: the server those layers come from is asleep.
  const liveLayersSupported = liveLoaded &&
    (predictions.calibration != null || predictions.data_sources?.airnow_monitors != null);
  const existingSensorsForMap = activeTab === "quantum" ? existingSensors : null;

  // Said to screen readers once a search has opened its tract.
  const searched = searchMarker && searchMarker.label === searchedTract?.label ? tractsByGeoid.get(searchedTract?.geoid) : null;
  const searchedText = searched ? [
    searchedTract.label,
    `${t(lang, "search.tract_name", tractNumber(searched.geoid))}, ${t(lang, "tooltip.county_name", String(searched.county ?? "").replace(/ County$/i, ""))}`,
    searched.pm25 != null && `PM2.5: ${Number(searched.pm25).toFixed(2)} µg/m³, ${translateCategory(lang, searched.category)}`,
  ].filter(Boolean).join(". ") : "";

  return (
    <LanguageContext.Provider value={langCtx}>
      <div className={`app-layout${panelTall ? " is-tall" : ""}${searchExpanded ? " is-searching" : ""}`} data-tab={activeTab}>
        <p className="visually-hidden" role="status">{searchedText}</p>
        <div className="sidebar" ref={sidebarRef}>
          <div className="sidebar-tabs" role="tablist" aria-label={t(lang, "tabs.aria")} onKeyDown={onTabKey}>
            <button
              ref={mapTabRef}
              role="tab"
              aria-selected={activeTab === "map"}
              tabIndex={activeTab === "map" ? 0 : -1}
              className={`sidebar-tab${activeTab === "map" ? " active" : ""}`}
              onClick={() => handleTabChange("map")}
            >
              {t(lang, "tabs.map")}
            </button>
            <button
              role="tab"
              aria-selected={activeTab === "quantum"}
              tabIndex={activeTab === "quantum" ? 0 : -1}
              className={`sidebar-tab${activeTab === "quantum" ? " active" : ""}`}
              onClick={() => handleTabChange("quantum")}
              onMouseEnter={preloadSensorPlacement}
            >
              {t(lang, "tabs.sensors")}
            </button>
            <button
              role="tab"
              aria-selected={activeTab === "guide"}
              tabIndex={activeTab === "guide" ? 0 : -1}
              className={`sidebar-tab${activeTab === "guide" ? " active" : ""}`}
              onClick={() => handleTabChange("guide")}
              onMouseEnter={preloadAirQualityGuide}
            >
              {t(lang, "tabs.guide")}
            </button>
            <button
              role="tab"
              aria-selected={activeTab === "alerts"}
              tabIndex={activeTab === "alerts" ? 0 : -1}
              className={`sidebar-tab${activeTab === "alerts" ? " active" : ""}`}
              onClick={() => handleTabChange("alerts")}
              onPointerEnter={preloadAlertsTab}
              onFocus={preloadAlertsTab}
            >
              {t(lang, "tabs.alerts")}
            </button>
          </div>

          {activeTab === "map" && (
            <SidePanel
              predictions={predictions}
              selectedTract={selectedTract}
              localWeather={localWeatherForTract}
              onDeselect={backToTexas}
              refreshing={refreshing}
              weatherLoading={weatherLoading}
              error={error}
              statewide={true}
              visitCount={visitCount}
              saved={showingSaved}
            />
          )}

          {activeTab !== "map" && (
            <LoadGuard key={activeTab} lang={lang}>
              <Suspense fallback={<>{activeTab !== "alerts" && <SidebarHeader visitCount={visitCount} />}<TabFallback /></>}>
                {activeTab === "quantum" && (
                  <SensorPlacement
                    quantumData={quantumData}
                    loading={quantumLoading}
                    error={quantumError}
                    onRetry={fetchQuantumData}
                    onViewSensor={handleViewSensor}
                    selectedTract={quantumSensors?.some((s) => s.geoid === selectedGeoid) ? selectedTract : null}
                    onDeselect={backToTexas}
                    visitCount={visitCount}
                  />
                )}
                {activeTab === "guide" && (
                  <>
                    <SidebarHeader visitCount={visitCount} />
                    <AirQualityGuide calibrated={predictions?.calibration != null} />
                  </>
                )}
                {activeTab === "alerts" && (
                  <AlertsTab onShowSensors={handleShowAlertSensors} mapZip={pickedZip} onZipSelect={setAlertZip} />
                )}
              </Suspense>
            </LoadGuard>
          )}
        </div>

        <button
          type="button"
          className="panel-grip"
          aria-expanded={panelTall}
          aria-label={t(lang, panelTall ? "panel_less" : "panel_more")}
          onClick={() => setPanelTall((v) => !v)}
        >
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <polyline points={panelTall ? "6 15 12 9 18 15" : "6 9 12 15 18 9"} />
          </svg>
        </button>

        <div className="map-wrapper">
          <button
            type="button"
            className="mobile-search-toggle"
            aria-label={`${t(lang, "search.open")}: ${searchMarker?.label ?? t(lang, "search.placeholder")}`}
            aria-expanded={searchExpanded}
            onClick={openSearch}
          >
            <SearchIcon />
            <span className={`mobile-search-text${searchMarker?.label ? " is-place" : ""}`} aria-hidden="true">
              {searchMarker?.label ?? t(lang, "search.placeholder")}
            </span>
          </button>
          <div
            className={`map-search-overlay${searchExpanded ? " expanded" : ""}`}
            {...(searchExpanded && { role: "dialog", "aria-modal": true, "aria-label": t(lang, "search.go") })}
          >
            <SearchBar
              onSearch={handleSearch}
              onClear={clearSearch}
              onClose={closeSearch}
              near={nearby}
              tracts={predictions?.tracts}
              shown={searchMarker?.label}
              picks={picksRef}
              predictionsReady={predictionsLoaded}
              expanded={searchExpanded}
            />
          </div>
          <MapView
            predictions={predictions?.tracts ?? NO_TRACTS}
            onTractSelect={handleTractSelect}
            onBackgroundClick={handleDeselect}
            selectedGeoid={selectedGeoid}
            searchMarker={searchMarker}
            statewide={true}
            sensorMarkers={sensorMarkersForMap}
            existingSensors={existingSensorsForMap}
            activeTab={activeTab}
            generatedAt={predictions?.generated_at ?? null}
            savedAt={showingSaved ? predictions.generated_at : null}
            liveLayersSupported={liveLayersSupported}
            alertHighlight={alertHighlight}
            onClearAlertHighlight={clearAlertHighlight}
            alertZip={alertZip}
            onAlertZipPick={handleAlertZipPick}
            onOutsideAlerts={leaveAlerts}
            homeAsks={homeAsks}
            viewRef={viewRef}
            live={liveLoaded}
            unreachable={unreachable}
          />
        </div>
      </div>
    </LanguageContext.Provider>
  );
}
