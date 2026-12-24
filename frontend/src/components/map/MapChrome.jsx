/**
 * What lies over the map, for both map engines: the legend with its layer
 * switches, the loading and saved-copy messages, the alerts chip, and a tract's
 * hover card.
 */
import { useEffect, useState } from "react";
import { BREAKPOINTS } from "../../utils/aqi.js";
import { t, translateCategory } from "../../i18n.js";
import { localStamp } from "../../utils/time.js";
import { useDismiss } from "../../utils/useDismiss.js";
import { alertPlace } from "./tips.js";

// Below this many EPA monitors reporting inside Texas, the legend says so.
const FEW_TEXAS_MONITORS = 10;
// Tracts or predictions still pending after this long: most likely a cold
// start (Render holds the request open while the server boots and runs its
// first compute), so say so instead of a bare "Loading".
const SLOW_LOAD_MS = 6000;

function LayerSwitch({ name, marker, label, live }) {
  return (
    <label className="legend-row legend-toggle">
      <input type="checkbox" checked={live.layers[name]} onChange={() => live.toggleLayer(name)} />
      <span className="legend-category">{label}</span>
      <span className={`legend-marker ${marker}`} aria-hidden="true" />
    </label>
  );
}

export function MapLegend({ lang, live, children }) {
  const [expanded, setExpanded] = useState(false); // small screens: opened with its button
  useDismiss(expanded, ".map-legend", ".mobile-legend-toggle", setExpanded);
  const few = live.layers.monitors && live.texasMonitorCount !== null && live.texasMonitorCount < FEW_TEXAS_MONITORS;
  return (
    <>
      <button
        type="button"
        className="mobile-legend-toggle"
        aria-label={t(lang, "legend_toggle_aria")}
        aria-expanded={expanded}
        onClick={() => setExpanded((v) => !v)}
      >
        {expanded ? (
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <line x1="18" y1="6" x2="6" y2="18" />
            <line x1="6" y1="6" x2="18" y2="18" />
          </svg>
        ) : (
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <circle cx="12" cy="12" r="9" />
            <line x1="12" y1="11" x2="12" y2="17" />
            <circle cx="12" cy="7.5" r="0.9" fill="currentColor" stroke="none" />
          </svg>
        )}
      </button>
      <div className={`map-legend${expanded ? " expanded" : ""}`}>
        {/* The title is uppercased; keep the unit as-is or µg reads as "MG". */}
        <div className="legend-title">PM2.5 <span style={{ textTransform: "none" }}>µg/m³</span><span className="legend-avg">{t(lang, "legend_avg")}</span></div>
        {BREAKPOINTS.map((b) => (
          <div className="legend-row" key={b.category}>
            <div className="legend-swatch" style={{ background: b.color }} />
            <span className="legend-category">{translateCategory(lang, b.category)}</span>
            <span className="legend-range">{b.label}</span>
          </div>
        ))}
        {live.togglesVisible && (
          <>
            <div className="legend-divider" />
            <LayerSwitch name="monitors" marker="is-monitor" label={t(lang, "layer_monitors")} live={live} />
            <LayerSwitch name="sensors" marker="is-sensor" label={t(lang, "layer_sensors")} live={live} />
            {few && <div className="legend-note">{t(lang, "monitors_few_note", live.texasMonitorCount)}</div>}
          </>
        )}
        {children}
      </div>
    </>
  );
}

/** The legend's line about the border drawn in the Alerts tab. */
export function AreaLegend({ lang }) {
  return (
    <>
      <div className="legend-divider" />
      <div className="legend-row legend-area-row">
        <span className="legend-area" aria-hidden="true" />
        <span className="legend-category">{t(lang, "alerts.map_area_legend")}</span>
      </div>
    </>
  );
}

/**
 * The message over the map. `status`: "loading" (the tract shapes), "waiting"
 * (the predictions, which a sleeping server can hold up), "retrying", "error",
 * "unreachable" (the predictions failed several times in a row),
 * or null once the map is drawn. savedAt: the time of the saved copy the map is drawn from, if it is.
 */
export function MapStatus({ status, savedAt, lang }) {
  const pending = status === "loading" || status === "waiting";
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    if (!pending) { setSlow(false); return undefined; }
    const id = setTimeout(() => setSlow(true), SLOW_LOAD_MS);
    return () => clearTimeout(id);
  }, [pending]);

  const key = pending ? (slow && status === "waiting" ? "map_waking_server" : "map_loading_tracts")
    : status === "retrying" ? "map_waking_server"
      : status === "error" ? "map_tracts_error"
        : status === "unreachable" ? "predictions_error_title" : null;
  // The map is drawn from the saved copy: say how old it is, out of the way at
  // the top, until live data replaces it.
  const note = !key && savedAt ? t(lang, "map_showing_saved", localStamp(savedAt, lang) ?? "") : null;
  // Always mounted so screen readers pick up the status change.
  return (
    <div className={`map-status-overlay${note ? " is-note" : ""}`} role="status" aria-live="polite">
      {(key || note) && (
        <div className={`map-status-card${pending ? " is-pending" : ""}${status === "error" || status === "unreachable" ? " is-error" : ""}`}>
          <span className="map-status-spinner" aria-hidden="true" />
          <span>{key ? t(lang, key) : note}</span>
        </div>
      )}
    </div>
  );
}

/**
 * "Sensors used for West Dallas · Clear", while the Alerts tab's highlight is on
 * the map (styles in components/alerts/alerts.css, which the Alerts tab has
 * loaded by the time it sets a highlight). Always mounted so screen readers
 * hear it appear.
 */
export function AlertChip({ highlight, onClear, lang }) {
  return (
    <div
      className="alerts-map-chip-wrap"
      role="status"
      aria-live="polite"
    >
      {highlight && (
        <div className="alerts-map-chip">
          <span className="alerts-map-chip-dot" aria-hidden="true" />
          <span className="alerts-map-chip-text">{t(lang, "alerts.map_chip", alertPlace(highlight, lang))}</span>
          <button type="button" onClick={onClear} aria-label={t(lang, "alerts.map_clear_aria")}>
            {t(lang, "alerts.map_clear")}
          </button>
        </div>
      )}
    </div>
  );
}

/** A tract's hover card. The engines move it by its ref, without re-rendering. */
export function TractCard({ tip, domRef, style, lang }) {
  if (!tip) return null;
  return (
    <div ref={domRef} className="custom-tract-tooltip" style={style}>
      <div className="ctt-name">{tip.name}</div>
      <div className="ctt-pm25" style={{ color: tip.color }}>
        {tip.pm25?.toFixed(2)} <span className="ctt-unit">µg/m³</span>
        <span className="ctt-aqi"> · {t(lang, "tooltip.aqi_label")} {tip.epaAqi}</span>
      </div>
      <div className="ctt-cat">{translateCategory(lang, tip.category)}</div>
      <div className="ctt-modeled">{t(lang, "tooltip.modeled_note")}</div>
      {tip.county && <div className="ctt-county">{t(lang, "tooltip.county_name", tip.county)}</div>}
    </div>
  );
}

/**
 * Where a hover card of the given size goes for a pointer at (x, y) in a map of
 * the given size: right of the pointer, or left or above where it would not fit.
 */
export function cardPosition(x, y, card, map) {
  const w = card?.offsetWidth || 180;
  const h = card?.offsetHeight || 110;
  const flipX = x + w + 20 > map.width;
  const flipY = y + h + 20 > map.height;
  return { left: x + (flipX ? -(w + 10) : 14), top: y + (flipY ? -(h + 10) : -10) };
}
