/**
 * The map: MapLibre draws it on the graphics chip, so panning and zooming stay
 * smooth with every tract, border and label on screen. What is drawn is in
 * mapStyle.js; this file starts the engine, keeps the drawing in step with the
 * page, and handles the pointer.
 *
 * React never re-renders while the map moves: hover cards and labels are moved
 * by their refs, and tract colors are worked out in the engine's own thread.
 *
 * If the engine cannot start, `onFail` tells MapView.jsx to show the classic
 * Leaflet map (MapClassic.jsx) instead.
 */
import { memo, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { LanguageContext } from "../../App";
import { t } from "../../i18n.js";
import { loadEngine } from "./engine.js";
import { registerTractTiles, tractNumber, TRACT_LAYER, TRACT_SOURCE, warmTiles } from "./tractTiles.js";
import { tractFill } from "./tractColors.js";
import { blendTracts } from "./tractBlend.js";
import { addRoadBadge, setBasemapLanguage, watchBasemap } from "./basemap.js";
import {
  AREA_OPACITY, COUNTY_LINE_OPACITY, DOT_LAYERS, emptyCollection, mapStyle, TRACT_LINE_OPACITY,
} from "./mapStyle.js";
import {
  alertSensorPoints, areaSources, existingPoints, readingPoints, recommendedPoints, zipAtPlace, zipBounds,
} from "./mapData.js";
import { loadAlertsArea, whenAlertsArea } from "./alertsArea.js";
import {
  easeInOut, fitZoom, flightMs, inClearView, keepOnTexas, MAX_ZOOM, minZoomFor, openCovers, paddingIn, stateView, TEXAS,
} from "./camera.js";
import { alertBounds, alertSensorTip, monitorTip, normGeoid, sensorTip, tractTip } from "./tips.js";
import { AlertChip, AreaLegend, cardPosition, MapLegend, MapStatus, TractCard } from "./MapChrome.jsx";
import { DotButtons, MapControls, MapCredits, MapTip } from "./MapControls.jsx";
import useLiveLayers from "./useLiveLayers.js";

const SEARCH_ZOOM = 12;
const FONT_WAIT_MS = 1500;
// The map appears once its first view is complete, or after this long.
const REVEAL_AFTER_MS = 900;
const TILE_RETRY_MS = 15000;
// A lost graphics context normally comes back at once; after this long it won't.
const CONTEXT_WAIT_MS = 8000;
// Opened on the Alerts tab, the map waits this long for the area's shapes before it starts without them.
const AREA_WAIT_MS = 2500;
const TIP_OFFSET = { "live-sensors": 9, "live-monitors": 13, recommended: 14, "alert-sensors": 15 };

// Very sharp phone screens (3x) are drawn at 2x: less than half the pixels, and the difference does not show.
const pixelRatio = () => Math.min(window.devicePixelRatio || 1, 2);

const stateViewIn = (el) => stateView(el.clientWidth, el.clientHeight, openCovers());
/** The view that shows `bounds`, or the whole state without any, at the map's present size. */
const viewOf = (map, bounds) => {
  const el = map.getContainer();
  return bounds ? map.cameraForBounds(bounds, { padding: paddingIn(el, bounds) }) : stateViewIn(el);
};

/** Called when a visitor is about to open the Alerts tab, so the flight there lands on a finished map. */
export function warmAlertsArea() {
  loadAlertsArea().then(({ bounds }) => {
    const el = document.querySelector(".map-canvas");
    if (!el) return; // the classic map is showing, which has no tiles to fetch
    const zoom = fitZoom(bounds, el.clientWidth, el.clientHeight, paddingIn(el, bounds));
    warmTiles(bounds, zoom);
    warmTiles(bounds, zoom - 1);
  }).catch(() => {});
}

/** Resolves once `el` takes up room on the page; a frame that is still hidden has none. */
function whenVisible(el) {
  if (el.clientWidth && el.clientHeight) return Promise.resolve();
  return new Promise((resolve) => {
    const watch = new ResizeObserver(() => {
      if (!el.clientWidth || !el.clientHeight) return;
      watch.disconnect();
      setTimeout(resolve); // after the browser has finished reporting sizes
    });
    watch.observe(el);
  });
}

/** Calls `fn` when the window moves to a screen of another sharpness. Returns a stop function. */
function onScreenChange(fn) {
  let query = null;
  const watch = () => {
    query?.removeEventListener("change", change);
    query = window.matchMedia(`(resolution: ${window.devicePixelRatio}dppx)`);
    query.addEventListener("change", change);
  };
  function change() { watch(); fn(); }
  watch();
  return () => query.removeEventListener("change", change);
}

function labelFonts() {
  const fonts = document.fonts;
  if (!fonts?.load) return Promise.resolve();
  return Promise.race([
    Promise.allSettled([fonts.load("600 24px Inter"), fonts.load("italic 500 24px Inter")]),
    new Promise((resolve) => setTimeout(resolve, FONT_WAIT_MS)),
  ]);
}

export default memo(function MapGL({
  predictions, onTractSelect, onBackgroundClick, selectedGeoid, searchMarker,
  sensorMarkers, existingSensors, activeTab = "map", generatedAt = null, savedAt = null,
  liveLayersSupported = false, alertHighlight = null, onClearAlertHighlight,
  alertZip = null, onAlertZipPick, onOutsideAlerts, homeAsks = 0, viewRef = null, unreachable = false, onFail,
}) {
  const { lang } = useContext(LanguageContext);
  const live = useLiveLayers({ generatedAt, liveLayersSupported, activeTab });

  const canvasRef = useRef(null);
  const cardRef = useRef(null);
  const tipRef = useRef(null);
  const libRef = useRef(null);
  const minZoomRef = useRef(3);

  // The engine's map while it can be drawn on: from its first style on, except
  // while the graphics context is lost. The effects below put everything back.
  const [map, setMap] = useState(null);
  const [shown, setShown] = useState(false); // the canvas has faded in
  const [tractsReady, setTractsReady] = useState(false);
  const [tractsFailed, setTractsFailed] = useState(false);
  const [host, setHost] = useState("stadia");
  const [hoveredId, setHoveredId] = useState(null); // tract under the pointer
  const [tip, setTip] = useState(null); // label of a dot or ZIP code
  const [zoomEnd, setZoomEnd] = useState({ atMin: false, atMax: false });
  const [area, setArea] = useState(null); // what alerts cover, once the Alerts tab has opened

  const predById = useMemo(() => {
    const m = new Map();
    for (const p of predictions ?? []) m.set(Number(p.geoid), p);
    return m;
  }, [predictions]);
  const tractColor = useMemo(() => tractFill(predictions), [predictions]);
  const hasColors = typeof tractColor !== "string";

  // What the map's event handlers read: always the latest, without re-binding them.
  const now = useRef({});
  now.current = {
    lang, activeTab, predById, live, sensorMarkers, alertHighlight, tractColor, area,
    alertZip, onTractSelect, onBackgroundClick, onAlertZipPick, onOutsideAlerts, onFail,
  };
  // Pointer and hover bookkeeping, outside React on purpose.
  const hover = useRef({
    map: null, tract: null, zip: null, point: null, anchor: null, frame: 0, tipAt: null, tipOffset: 0, wheelAt: -Infinity,
  }).current;
  // Whether the visitor's own hand started a movement. The engine marks those
  // with the event behind them, except for a single notch of a mouse wheel.
  const byVisitor = useCallback((e) => Boolean(e.originalEvent) || performance.now() - hover.wheelAt < 400, [hover]);
  const selectedRef = useRef(null);
  const zoomGoal = useRef(null); // where the zoom buttons are heading
  const heading = useRef(null); // the view that a flight under way leads to
  // Set while the map shows a view it chose itself: {bounds} of the alerts area,
  // or no bounds for the whole state. That view keeps fitting the window.
  const framed = useRef(null);
  const drawn = useRef({}); // the alerts-area shapes the engine has, by source
  const trip = useRef(null); // the Alerts tab's {view to go back to, whether the visitor moved the map since}

  // ── Small helpers that work on the live map ───────────────────────────────

  // The engine drops its style the moment the graphics context is lost. Effects
  // of the render before that may still be waiting to run, so they ask this first.
  const drawable = useCallback(() => map !== null && hover.map === map, [map, hover]);

  const placeCard = useCallback(() => {
    const el = cardRef.current;
    const box = canvasRef.current;
    if (!el || !box || !hover.map || !hover.anchor) return;
    const p = hover.map.project(hover.anchor);
    const pos = cardPosition(p.x, p.y, el, { width: box.clientWidth, height: box.clientHeight });
    el.style.transform = `translate3d(${Math.round(pos.left)}px, ${Math.round(pos.top)}px, 0)`;
  }, [hover]);

  // Centered over its dot; below it, or shifted sideways, where that would leave the map.
  const placeTip = useCallback(() => {
    const el = tipRef.current;
    const box = canvasRef.current;
    if (!el || !box || !hover.map || !hover.tipAt) return;
    const p = hover.map.project(hover.tipAt);
    const w = el.offsetWidth;
    const above = p.y - hover.tipOffset - el.offsetHeight;
    const left = Math.max(6, Math.min(box.clientWidth - w - 6, p.x - w / 2));
    const top = above >= 6 ? above : p.y + hover.tipOffset;
    el.style.transform = `translate3d(${left.toFixed(1)}px, ${top.toFixed(1)}px, 0)`;
  }, [hover]);

  // The white outline costs nothing while no tract is hovered or selected.
  const showOutline = useCallback(() => {
    hover.map?.setPaintProperty("tract-outline", "line-opacity",
      hover.tract !== null || selectedRef.current !== null ? 1 : 0, { validate: false });
  }, [hover]);

  const setTractState = useCallback((id, state) => {
    if (id !== null) hover.map?.setFeatureState({ source: TRACT_SOURCE, sourceLayer: TRACT_LAYER, id }, state);
  }, [hover]);

  const hoverTract = useCallback((id) => {
    if (hover.tract === id) return;
    setTractState(hover.tract, { hover: false });
    hover.tract = id;
    setTractState(id, { hover: true });
    showOutline();
    setHoveredId(id);
  }, [hover, setTractState, showOutline]);

  const hoverZip = useCallback((zip) => {
    if (hover.zip === zip) return;
    const set = (id, on) => id !== null && hover.map?.setFeatureState({ source: "alert-zips", id }, { hover: on });
    set(hover.zip, false);
    hover.zip = zip;
    set(zip, true);
  }, [hover]);

  const showTip = useCallback((next, lngLat) => {
    hover.tipAt = lngLat;
    hover.tipOffset = next?.offset ?? 0;
    setTip((prev) => (prev?.key === next?.key ? prev : next));
    if (next) placeTip();
  }, [hover, placeTip]);

  const clearHover = useCallback(() => {
    hoverTract(null);
    hoverZip(null);
    showTip(null, null);
    hover.anchor = null;
  }, [hover, hoverTract, hoverZip, showTip]);

  // ── Start the engine, once ────────────────────────────────────────────────

  useEffect(() => {
    let cancelled = false;
    let m = null;
    const undo = [];
    const box = canvasRef.current;
    const startsInAlerts = now.current.activeTab === "alerts";
    // The first view's tracts travel while the engine is still on its way.
    if (startsInAlerts) warmAlertsArea();
    else warmTiles(TEXAS, stateViewIn(box).zoom, "high");

    (async () => {
      const [lib, area] = await Promise.all([
        loadEngine(),
        startsInAlerts
          ? Promise.race([loadAlertsArea().catch(() => null), new Promise((resolve) => setTimeout(resolve, AREA_WAIT_MS))])
          : null,
        labelFonts(),
        whenVisible(box),
      ]);
      if (cancelled) return;
      libRef.current = lib;
      registerTractTiles(lib);
      minZoomRef.current = minZoomFor(box.clientWidth, box.clientHeight);

      const style = () => mapStyle({ lang: now.current.lang, tractColor: now.current.tractColor });
      m = new lib.Map({
        container: box,
        style: style(),
        ...(area ? { bounds: area.bounds, fitBoundsOptions: { padding: paddingIn(box, area.bounds) } } : stateViewIn(box)),
        transformConstrain: keepOnTexas(() => minZoomRef.current),
        minZoom: 0, // keepOnTexas holds the real limit
        maxZoom: MAX_ZOOM,
        renderWorldCopies: false,
        dragRotate: false,
        pitchWithRotate: false,
        touchPitch: false,
        maxPitch: 0,
        attributionControl: false,
        fadeDuration: 220,
        clickTolerance: 4,
        pixelRatio: pixelRatio(),
        validateStyle: import.meta.env.DEV,
        locale: { "Map.Title": t(now.current.lang, "map_aria") },
      });
      box.__map = m; // for the browser tests
      framed.current = { bounds: area?.bounds };
      // The engine overlooks a change of size in its first moment, when a page can still be settling.
      const settle = new ResizeObserver(() => {
        settle.disconnect();
        const canvas = m.getCanvas();
        if (canvas.clientWidth !== box.clientWidth || canvas.clientHeight !== box.clientHeight) m.resize();
      });
      settle.observe(box);
      undo.push(() => settle.disconnect());
      m.touchZoomRotate.disableRotation();
      m.keyboard.disableRotation();
      m.scrollZoom.setWheelZoomRate(1 / 200); // about a third of a zoom level per wheel notch
      undo.push(watchBasemap(m, () => setHost("openfreemap"), { busy: () => !m.isSourceLoaded(TRACT_SOURCE) }));

      // Started on the alerts area: leaving the tab leads to the whole state.
      if (area) trip.current = { back: null, moved: false };

      // A lost graphics context (a laptop waking up, a busy phone) normally comes
      // back by itself. The wait for it starts over when the page wakes up: the
      // timers of a page that was put to sleep are long overdue by then.
      let lostTimer = 0;
      const waitForContext = () => {
        clearTimeout(lostTimer);
        lostTimer = setTimeout(() => {
          if (document.hidden) waitForContext();
          else now.current.onFail?.(new Error("graphics context lost"));
        }, CONTEXT_WAIT_MS);
      };
      const waitAgain = () => { if (lostTimer) waitForContext(); };
      const wakeUps = [[document, "resume"], [document, "visibilitychange"], [window, "pageshow"]];
      wakeUps.forEach(([target, type]) => target.addEventListener(type, waitAgain));
      undo.push(() => {
        clearTimeout(lostTimer);
        wakeUps.forEach(([target, type]) => target.removeEventListener(type, waitAgain));
      });
      m.on("webglcontextlost", () => {
        hover.map = null;
        clearHover();
        flushSync(() => setMap(null)); // at once, so that the effects always run again on the next style
        waitForContext();
      });
      m.on("webglcontextrestored", () => {
        waitAgain();
        if (!m.style) m.setStyle(style()); // lost before its first style was in place, the engine has none to go back to
      });

      // The style is in place: at the start, and again after a lost context.
      m.on("style.load", () => {
        if (cancelled) return;
        clearTimeout(lostTimer);
        lostTimer = 0;
        addRoadBadge(m);
        blendTracts(m);
        drawn.current = {};
        hover.map = m;
        setMap(m);
      });

      const reveal = () => { if (!cancelled) setShown(true); };
      m.once("load", reveal);
      const revealTimer = setTimeout(reveal, REVEAL_AFTER_MS);
      undo.push(() => clearTimeout(revealTimer));

      // Tract tiles: ready once the first view has them; a failure (after the
      // loader's own retries) is tried again until it works.
      let gotTract = false;
      let retryTimer = 0;
      m.on("sourcedata", (e) => {
        if (e.sourceId !== TRACT_SOURCE) return;
        if (e.tile?.state === "loaded") gotTract = true;
        if (gotTract && m.isSourceLoaded(TRACT_SOURCE)) {
          setTractsReady(true);
          setTractsFailed(false);
        }
      });
      m.on("error", (e) => {
        if (e.sourceId !== TRACT_SOURCE) {
          if (!e.sourceId) console.warn("Map:", e.error?.message);
          return;
        }
        setTractsFailed(true);
        clearTimeout(retryTimer);
        retryTimer = setTimeout(() => { if (hover.map) m.refreshTiles(TRACT_SOURCE); }, TILE_RETRY_MS);
      });
      undo.push(() => clearTimeout(retryTimer));

      const onZoom = () => {
        const z = m.getZoom();
        const next = { atMin: z <= minZoomRef.current + 0.01, atMax: z >= MAX_ZOOM - 0.01 };
        setZoomEnd((prev) => (prev.atMin === next.atMin && prev.atMax === next.atMax ? prev : next));
      };
      m.on("zoomend", () => { zoomGoal.current = null; onZoom(); });
      m.on("moveend", () => { heading.current = null; });
      onZoom();
      const sharpen = () => { if (m.getPixelRatio() !== pixelRatio()) m.setPixelRatio(pixelRatio()); };
      m.on("resize", () => {
        minZoomRef.current = minZoomFor(box.clientWidth, box.clientHeight);
        sharpen();
        const goal = framed.current ? viewOf(m, framed.current.bounds) : heading.current;
        if (goal && heading.current) { // the engine would end the flight at the old middle of the map
          m.easeTo({ ...goal, duration: 600, easing: easeInOut });
          heading.current = m.isMoving() ? { center: lib.LngLat.convert(goal.center), zoom: goal.zoom } : null;
        } else if (goal) {
          m.jumpTo(goal);
        } else if (m.getZoom() < minZoomRef.current) {
          m.jumpTo({ zoom: minZoomRef.current });
        }
        onZoom(); // the limit has moved, so the zoom-out button may be back in use
      });
      undo.push(onScreenChange(sharpen));

      watchPointer(m);
      undo.push(pinchInSafari(m));
    })().catch((e) => {
      if (cancelled) return;
      console.warn("The new map could not start:", e?.message);
      now.current.onFail?.(e);
    });

    return () => {
      cancelled = true;
      cancelAnimationFrame(hover.frame);
      undo.forEach((fn) => fn());
      hover.map = null;
      m?.remove();
    };

    // ── Pointer ─────────────────────────────────────────────────────────────

    function watchPointer(mm) {
      const canvas = mm.getCanvasContainer();
      let touch = false; // the last press came from a finger or pen
      canvas.addEventListener("pointerdown", (e) => { touch = e.pointerType !== "mouse"; }, true);
      // A trackpad pinch arrives as a wheel event with ctrlKey set. At this rate
      // the map grows exactly as much as the fingers spread.
      canvas.addEventListener("wheel", (e) => {
        hover.wheelAt = performance.now();
        mm.scrollZoom.setZoomRate(e.ctrlKey ? 1 / 50 : 1 / 100);
      }, { capture: true, passive: true });

      const near = (p, r) => [[p.x - r, p.y - r], [p.x + r, p.y + r]];
      /** The topmost dot at a point, with its data and label. */
      const dotAt = (p, reach) => {
        const found = mm.queryRenderedFeatures(near(p, reach), { layers: DOT_LAYERS });
        if (!found.length) return null;
        // The topmost kind of dot, and of those the closest one.
        const order = (f) => {
          const at = mm.project(f.geometry.coordinates);
          return DOT_LAYERS.indexOf(f.layer.id) * 1e4 + Math.hypot(at.x - p.x, at.y - p.y);
        };
        const best = found.reduce((a, b) => (order(b) < order(a) ? b : a));
        const { live: l, sensorMarkers: rec, alertHighlight: hl, lang: lg } = now.current;
        const i = best.properties.i;
        const id = best.layer.id;
        const item = id === "live-sensors" ? l.sensors?.[i]
          : id === "live-monitors" ? l.monitors?.[i]
            : id === "recommended" ? rec?.[i] : hl?.sensors?.[i];
        if (!item) return null;
        const text = id === "live-sensors" ? sensorTip(item, l.calibrated, lg)
          : id === "live-monitors" ? monitorTip(item, lg)
            : id === "recommended" ? recommendedTip(item, lg) : alertSensorTip(item, hl, lg);
        return { id, item, tip: { ...text, key: `${id}-${i}-${lg}`, offset: TIP_OFFSET[id] }, lngLat: [item.lon, item.lat] };
      };
      const tractAt = (p) => mm.queryRenderedFeatures([p.x, p.y], { layers: ["tract-fill"] })[0]?.id ?? null;
      const zipAt = (p) => mm.queryRenderedFeatures([p.x, p.y], { layers: ["zip-hover"] })[0]?.properties.zip ?? null;
      const cursor = (value) => { canvas.style.cursor = value; };

      const look = () => {
        hover.frame = 0;
        const p = hover.point;
        if (!p || !hover.map || mm.isMoving()) return;
        const { activeTab: tab, lang: lg } = now.current;
        const dot = dotAt(p, 2);
        if (dot) {
          hoverTract(null);
          hoverZip(null);
          showTip(dot.tip, dot.lngLat);
          cursor(dot.id === "recommended" ? "pointer" : "default");
          return;
        }
        if (tab === "alerts") {
          const zip = zipAt(p);
          hoverZip(zip);
          showTip(zip && zip !== now.current.alertZip && { key: `zip-${zip}-${lg}`, title: `ZIP ${zip}`, lines: [t(lg, "alerts.map_zip_hint")], offset: 14 },
            zip && mm.unproject([p.x, p.y]));
          cursor(zip ? "pointer" : "");
          return;
        }
        showTip(null, null);
        const id = tab === "map" ? tractAt(p) : null;
        hover.anchor = mm.unproject([p.x, p.y]);
        hoverTract(id);
        placeCard();
        cursor(id !== null && now.current.predById.has(id) ? "pointer" : "");
      };
      const later = () => { hover.frame ||= requestAnimationFrame(look); };

      mm.on("mousemove", (e) => {
        if (touch) return; // browsers follow a tap with a made-up mouse move
        hover.point = e.point;
        later();
      });
      canvas.addEventListener("pointermove", (e) => { if (e.pointerType === "mouse") touch = false; }, { passive: true });
      mm.on("mouseout", () => { hover.point = null; clearHover(); cursor(""); });
      mm.on("move", () => { placeCard(); placeTip(); });
      mm.on("moveend", later);
      mm.on("dragstart", () => cursor("grabbing"));
      mm.on("dragend", () => cursor(""));
      mm.on("movestart", (e) => {
        if (byVisitor(e)) framed.current = null;
        else clearHover(); // a flight carries the map away from under the pointer
      });

      mm.on("click", (e) => {
        if (!hover.map) return;
        const { activeTab: tab } = now.current;
        const dot = dotAt(e.point, touch ? 12 : 2);
        if (dot) {
          if (touch) showTip(dot.tip, dot.lngLat);
          if (dot.id === "recommended") now.current.onTractSelect?.(dot.item.geoid);
          return;
        }
        if (touch) showTip(null, null);
        if (tab === "alerts") {
          const zip = zipAt(e.point);
          if (!zip) return;
          showTip(null, null);
          now.current.onAlertZipPick?.(zip);
          return;
        }
        const id = tractAt(e.point);
        if (id === null) now.current.onBackgroundClick?.();
        else if (tab === "map") now.current.onTractSelect?.(normGeoid(id)); // elsewhere, tracts are only a backdrop
      });
    }

    /** Safari on a Mac reports a trackpad pinch its own way; other browsers send wheel events. */
    function pinchInSafari(mm) {
      if (typeof window.GestureEvent === "undefined" || navigator.maxTouchPoints > 1) return () => {};
      const el = mm.getCanvasContainer();
      let zoom0 = 0;
      let around = null;
      const start = (e) => {
        e.preventDefault();
        const r = el.getBoundingClientRect();
        around = mm.unproject([e.clientX - r.left, e.clientY - r.top]);
        zoom0 = mm.getZoom();
        mm.stop();
      };
      const change = (e) => {
        e.preventDefault();
        if (around && e.scale > 0) mm.easeTo({ zoom: zoom0 + Math.log2(e.scale), around, duration: 0 }, { originalEvent: e });
      };
      const end = (e) => { e.preventDefault(); around = null; };
      const list = [["gesturestart", start], ["gesturechange", change], ["gestureend", end]];
      list.forEach(([name, fn]) => el.addEventListener(name, fn, { passive: false }));
      return () => list.forEach(([name, fn]) => el.removeEventListener(name, fn));
    }
    // The map is built once; everything that changes reaches it through `now` and the effects below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ── Tracts: colors, first appearance, selection ───────────────────────────

  useEffect(() => {
    if (drawable()) map.setPaintProperty("tract-fill", "fill-color", tractColor, { validate: false });
  }, [map, drawable, tractColor]);

  // The tracts stay hidden until they have their colors, then fade in.
  useEffect(() => {
    if (!drawable() || !hasColors || !tractsReady) return undefined;
    const appear = () => {
      if (!map.isSourceLoaded(TRACT_SOURCE)) return;
      map.off("render", appear);
      map.setPaintProperty("tract-fill", "fill-opacity", 1);
      map.setPaintProperty("tract-line", "line-opacity", TRACT_LINE_OPACITY);
      map.setPaintProperty("county-line", "line-opacity", COUNTY_LINE_OPACITY);
    };
    map.on("render", appear);
    map.triggerRepaint();
    return () => map.off("render", appear);
  }, [map, drawable, hasColors, tractsReady]);

  // The selected tract belongs to the Map and Sensors tabs' panels; the Alerts
  // tab is about ZIP codes.
  const alertsOpen = activeTab === "alerts";
  const shownTract = alertsOpen ? null : selectedGeoid;
  useEffect(() => {
    if (!drawable()) return;
    const id = shownTract ? Number(shownTract) : null;
    if (selectedRef.current !== id) setTractState(selectedRef.current, { selected: false });
    selectedRef.current = id;
    setTractState(id, { selected: true });
    showOutline();
  }, [drawable, shownTract, setTractState, showOutline]);

  // ── Dots ──────────────────────────────────────────────────────────────────

  const setPoints = useCallback((id, data) => { if (drawable()) map.getSource(id)?.setData(data); }, [map, drawable]);
  useEffect(() => { setPoints("live-sensors", readingPoints(live.sensors)); }, [setPoints, live.sensors]);
  useEffect(() => { setPoints("live-monitors", readingPoints(live.monitors)); }, [setPoints, live.monitors]);
  useEffect(() => { setPoints("existing-sensors", existingPoints(existingSensors)); }, [setPoints, existingSensors]);
  useEffect(() => { setPoints("recommended", recommendedPoints(sensorMarkers)); }, [setPoints, sensorMarkers]);
  useEffect(() => { setPoints("alert-sensors", alertSensorPoints(alertHighlight)); }, [setPoints, alertHighlight]);
  // A label must not outlive its dot, or offer a ZIP code that is already open.
  useEffect(() => { showTip(null, null); }, [showTip, live.sensors, live.monitors, sensorMarkers, alertHighlight, alertZip, activeTab, lang]);
  useEffect(() => { if (activeTab !== "map") hoverTract(null); }, [activeTab, hoverTract]);
  useEffect(() => {
    if (!drawable()) return;
    setBasemapLanguage(map, lang);
    map.getCanvas().setAttribute("aria-label", t(lang, "map_aria"));
  }, [map, drawable, lang]);

  // ── Camera ────────────────────────────────────────────────────────────────

  /** Flies to {center, zoom}. How long it takes depends on how far it is. `frame`: see `framed`. */
  const flyTo = useCallback(({ center, zoom }, frame = null) => {
    const from = map.getCenter();
    const to = libRef.current.LngLat.convert(center);
    const width = map.getContainer().clientWidth;
    map.flyTo({
      center: to, zoom, curve: 1.3, easing: easeInOut,
      duration: flightMs({ lng: from.lng, lat: from.lat, zoom: map.getZoom() }, { lng: to.lng, lat: to.lat, zoom }, width),
    });
    framed.current = frame;
    heading.current = map.isMoving() ? { center: to, zoom } : null; // set last: flyTo ends the flight before it
  }, [map]);

  const flyToBounds = useCallback(([w, s, e, n], options) => {
    const camera = map.cameraForBounds([[w, s], [e, n]], options);
    if (camera) flyTo(camera);
  }, [map, flyTo]);

  // A searched place, or a recommended sensor picked in the list (no pin): once per target.
  const pin = useRef({ target: null, marker: null }).current;
  useEffect(() => {
    if (!drawable() || pin.target === searchMarker) return;
    pin.target = searchMarker;
    pin.marker?.remove();
    pin.marker = null;
    if (!searchMarker) return;
    const at = new libRef.current.LngLat(searchMarker.lon, searchMarker.lat);
    const el = document.createElement("div");
    el.className = "map-pin";
    el.setAttribute("aria-hidden", "true");
    el.innerHTML = '<svg width="30" height="40" viewBox="0 0 30 40"><path d="M15 38.5C15 38.5 27.5 24 27.5 14.5A12.5 12.5 0 0 0 2.5 14.5C2.5 24 15 38.5 15 38.5Z" fill="#0077b6" stroke="#fff" stroke-width="2.4"/><circle cx="15" cy="14.5" r="4.6" fill="#fff"/></svg>';
    if (searchMarker.pin !== false) pin.marker = new libRef.current.Marker({ element: el, anchor: "bottom" }).setLngLat(at).addTo(map);
    // A city or a county is shown whole, anything smaller from close by.
    const frame = map.getContainer();
    const box = searchMarker.bounds;
    const padding = box && paddingIn(frame, box);
    if (box && fitZoom(box, frame.clientWidth, frame.clientHeight, padding) < SEARCH_ZOOM) flyToBounds(box, { padding });
    else flyTo({ center: at, zoom: SEARCH_ZOOM });
    // In the Alerts tab, a searched address also looks up its ZIP code.
    if (trip.current) trip.current.moved = true;
    const { area: covered, activeTab: tab } = now.current;
    const zip = tab === "alerts" && covered ? zipAtPlace(covered, at.lng, at.lat) : null;
    if (zip) now.current.onAlertZipPick?.(zip);
    else if (tab === "alerts" && covered) now.current.onOutsideAlerts?.();
  }, [map, drawable, searchMarker, flyTo, flyToBounds, pin]);

  // Where the map looks, for a search that starts with what is near.
  useEffect(() => {
    if (!map || !viewRef) return undefined;
    viewRef.current = () => ({ lat: map.getCenter().lat, lon: map.getCenter().lng, zoom: map.getZoom() });
    return () => { viewRef.current = null; };
  }, [map, viewRef]);

  // "Show sensors on map" in the Alerts tab: fit them once. Not repeated for a
  // new language, and skipped by the Alerts tab's own way back (below).
  const fitted = useRef(null);
  useEffect(() => {
    if (!drawable() || fitted.current === alertHighlight) return;
    fitted.current = alertHighlight;
    const b = alertHighlight && alertBounds(alertHighlight);
    if (!b) return;
    const box = [b.west, b.south, b.east, b.north];
    const p = paddingIn(map.getContainer(), box);
    // Room for the dots' own size, for the note at the bottom left (up to 103 px
    // high with its margin), and on phones for the zoom buttons (up to 54 px).
    const padding = { top: p.top + 24, right: p.right + 24, bottom: Math.max(p.bottom + 56, 116), left: Math.max(p.left + 24, 70) };
    flyToBounds(box, { padding, maxZoom: 11 });
  }, [map, drawable, alertHighlight, flyToBounds]);

  // ── Alerts tab: go to the covered area, draw its border, gray out the rest ─

  useEffect(() => (alertsOpen && !area ? whenAlertsArea(setArea) : undefined), [alertsOpen, area]);

  const shapes = useMemo(() => (area ? areaSources(area) : null), [area]);
  useEffect(() => {
    if (!drawable()) return undefined;
    if (!alertsOpen) {
      if (!trip.current) return undefined;
      // The tab has closed: everything it drew fades, and the map flies back to where it was.
      const { back, moved } = trip.current;
      trip.current = null;
      hoverZip(null);
      for (const [layer, paint] of Object.entries(AREA_OPACITY)) {
        for (const prop of Object.keys(paint)) map.setPaintProperty(layer, prop, 0);
      }
      // Hidden ZIP labels would still push place names aside.
      drawn.current["alert-zip-points"] = null;
      map.getSource("alert-zip-points")?.setData(emptyCollection());
      if (!moved && !now.current.alertHighlight) flyTo(back ?? viewOf(map), back ? null : {});
      return undefined;
    }
    if (!area) return undefined;
    // Handing over shapes takes the engine a moment, so only what is not there yet.
    const draw = (id) => {
      if (drawn.current[id] === shapes[id]) return;
      drawn.current[id] = shapes[id];
      map.getSource(id)?.setData(shapes[id]);
    };
    ["alert-mask", "alert-outline", "alert-outline-soft"].forEach(draw);
    // The 95 ZIP codes are by far the largest: they wait until the flight has landed.
    const drawZips = () => ["alert-zips", "alert-zip-points"].forEach(draw);
    for (const [layer, paint] of Object.entries(AREA_OPACITY)) {
      for (const [prop, value] of Object.entries(paint)) map.setPaintProperty(layer, prop, value, { validate: false });
    }
    const onMove = (e) => { if (byVisitor(e) && trip.current) trip.current.moved = true; };
    map.on("movestart", onMove);
    if (!trip.current) {
      const at = { center: map.getCenter(), zoom: map.getZoom() };
      const there = viewOf(map, area.bounds) ?? at;
      // While flying somewhere, that place is the view to come back to.
      const here = heading.current ?? at;
      // Opened on the Alerts tab, the map already looks at the area; there is no
      // earlier view, so leaving goes to the whole state.
      const already = Math.abs(here.zoom - there.zoom) < 0.02 && Math.abs(here.center.lng - there.center.lng) < 0.01;
      const wholeState = framed.current && !framed.current.bounds; // fitted anew on the way back
      trip.current = { back: already || wholeState ? null : here, moved: false };
      if (!already) flyTo(there, { bounds: area.bounds });
    }
    if (map.isMoving()) map.once("moveend", drawZips);
    else drawZips();
    return () => {
      map.off("movestart", onMove);
      map.off("moveend", drawZips);
    };
  }, [map, drawable, area, shapes, alertsOpen, flyTo, hoverZip, byVisitor]);

  // The ZIP code looked up in the tab, outlined; brought into view if it cannot be seen.
  useEffect(() => {
    if (!drawable() || !area) return;
    const filter = ["==", ["get", "zip"], alertsOpen ? alertZip ?? "" : ""];
    map.setFilter("zip-picked", filter, { validate: false });
    map.setFilter("zip-picked-glow", filter, { validate: false });
    const b = alertsOpen && alertZip ? zipBounds(area, alertZip) : null;
    if (!b || map.isMoving()) return;
    const el = map.getContainer();
    const nw = map.project([b[0], b[3]]);
    const se = map.project([b[2], b[1]]);
    const seen = se.x - nw.x > 14
      && inClearView((nw.x + se.x) / 2, (nw.y + se.y) / 2, el.clientWidth, el.clientHeight, openCovers());
    if (!seen) flyToBounds(b, { padding: paddingIn(el, b), maxZoom: Math.max(map.getZoom(), 10) });
  }, [map, drawable, area, alertsOpen, alertZip, flyToBounds]);

  // ── Buttons ───────────────────────────────────────────────────────────────

  // Quick presses add up instead of each starting from a half-finished zoom.
  const zoomBy = (step) => {
    if (!map) return;
    if (trip.current) trip.current.moved = true;
    framed.current = null;
    const goal = Math.min(MAX_ZOOM, Math.max(minZoomRef.current, (zoomGoal.current ?? map.getZoom()) + step));
    map.easeTo({ zoom: goal, duration: 320, easing: (x) => 1 - (1 - x) ** 3 });
    zoomGoal.current = map.isMoving() ? goal : null; // set last: easeTo ends the zoom before it
  };
  const goHome = () => {
    if (!map) return;
    if (trip.current) trip.current.moved = false;
    const bounds = alertsOpen ? area?.bounds : undefined;
    const view = viewOf(map, bounds);
    if (view) flyTo(view, { bounds });
  };
  // "Back to all of Texas" in the panel.
  const homeAsked = useRef(homeAsks);
  useEffect(() => {
    if (homeAsked.current === homeAsks) return;
    homeAsked.current = homeAsks;
    goHome();
  });

  // The keyboard has reached an EPA dot: its label opens, and the map goes there
  // if the dot is out of sight, or closer when it is picked.
  const monitorDots = useMemo(() => (alertsOpen ? [] : live.monitors ?? []).map((monitor, i) => ({
    id: monitor.id ?? i,
    tip: { ...monitorTip(monitor, lang), key: `live-monitors-${i}-${lang}`, offset: TIP_OFFSET["live-monitors"] },
    at: [monitor.lon, monitor.lat],
  })), [alertsOpen, live.monitors, lang]);
  const showDot = ({ tip: text, at }, picked = false) => {
    if (!map) return;
    const el = map.getContainer();
    const p = map.project(at);
    if (picked) flyTo({ center: at, zoom: Math.max(map.getZoom(), 10) });
    else if (!inClearView(p.x, p.y, el.clientWidth, el.clientHeight, openCovers())) flyTo({ center: at, zoom: map.getZoom() });
    hover.point = null;
    showTip(text, at); // set last: a flight clears labels as it starts
  };

  const clearHighlight = () => {
    onClearAlertHighlight?.();
    map?.getCanvas().focus(); // the button that had the focus is gone
  };

  const hovered = hoveredId === null ? null : predById.get(hoveredId);
  const card = tractTip(hovered, hovered && tractNumber(hovered.geoid), hovered?.geoid, lang);
  // Their size, and so their place, is known only once they are laid out.
  useLayoutEffect(() => { placeCard(); placeTip(); });

  const status = tractsFailed && !tractsReady ? "error"
    : !map || !tractsReady ? "loading"
      : !hasColors ? (unreachable ? "unreachable" : "waiting") : null;

  return (
    <div className="map-root">
      {/* The engine keeps its own classes on the inner element, so the fade is on the outer one. */}
      <div className={`map-fade${shown ? " is-shown" : ""}`}>
        <div ref={canvasRef} className="map-canvas" />
      </div>
      <DotButtons
        dots={monitorDots}
        label={t(lang, "layer_monitors")}
        onFocus={showDot}
        onBlur={() => showTip(null, null)}
        onPick={(dot) => showDot(dot, true)}
      />
      <MapControls
        lang={lang}
        onZoomIn={() => zoomBy(1)}
        onZoomOut={() => zoomBy(-1)}
        onHome={goHome}
        forAlerts={alertsOpen}
        {...zoomEnd}
      />
      <MapLegend lang={lang} live={live}>
        {alertsOpen && <AreaLegend lang={lang} />}
      </MapLegend>
      <MapCredits host={host} />
      <div ref={cardRef} className="map-card-anchor"><TractCard tip={card} lang={lang} /></div>
      <MapTip tip={tip} domRef={tipRef} />
      <MapStatus status={status} savedAt={savedAt} lang={lang} />
      <AlertChip highlight={alertHighlight} onClear={clearHighlight} lang={lang} />
    </div>
  );
});

/** A recommended sensor's label: its rank, and the two scores behind it. */
function recommendedTip(sensor, lang) {
  const pct = (v) => ((v || 0) * 100).toFixed(0);
  return {
    title: `#${sensor.placement_rank} ${t(lang, "quantum.recommended_sensor")}`,
    lines: [`${t(lang, "quantum.ej_abbr")}: ${pct(sensor.ej_priority)}% | ${t(lang, "quantum.cov_abbr")}: ${pct(sensor.coverage_need)}%`],
  };
}
