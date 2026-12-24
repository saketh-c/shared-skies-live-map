/** Buttons and small print over the map: zoom, back to all of Texas, map credits. */
import { ATTRIBUTION } from "./basemap.js";
import { t } from "../../i18n.js";

const icon = (children, size = 18, weight = 2.2) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={weight} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    {children}
  </svg>
);
const TEXAS_ICON = icon(
  <path d="M7.3 16.2L2 10.9L7.4 10.9L7.5 2.6L12.1 2.6L12.6 6.6L16.5 7.8L19.4 7.3L21.2 8.1L21.2 10.9L22 12.6L21.5 15.1L16.8 18.1L16.2 19.5L16.5 21.4L13.5 20.7L12.9 18.7L10 14.8L8 14.9Z" />,
  20, 2,
);
const FIT_ICON = icon(
  <><path d="M4 9V5a1 1 0 0 1 1-1h4" /><path d="M20 9V5a1 1 0 0 0-1-1h-4" /><path d="M4 15v4a1 1 0 0 0 1 1h4" /><path d="M20 15v4a1 1 0 0 1-1 1h-4" /></>,
);

/**
 * The last button shows all of Texas or, in the Alerts tab, the whole area that
 * alerts cover. A zoom button at its limit is only marked as off: one that is
 * really off would drop the keyboard's focus.
 */
export function MapControls({ lang, onZoomIn, onZoomOut, onHome, forAlerts, atMax, atMin }) {
  const homeLabel = t(lang, forAlerts ? "map_home_alerts" : "map_home");
  return (
    <div className="map-controls" role="group" aria-label={t(lang, "map_controls_aria")}>
      <button type="button" onClick={onZoomIn} aria-disabled={atMax} aria-label={t(lang, "map_zoom_in")} title={t(lang, "map_zoom_in")}>
        {icon(<><line x1="12" y1="5" x2="12" y2="19" /><line x1="5" y1="12" x2="19" y2="12" /></>)}
      </button>
      <button type="button" onClick={onZoomOut} aria-disabled={atMin} aria-label={t(lang, "map_zoom_out")} title={t(lang, "map_zoom_out")}>
        {icon(<line x1="5" y1="12" x2="19" y2="12" />)}
      </button>
      <button type="button" onClick={onHome} aria-label={homeLabel} title={homeLabel}>
        {forAlerts ? FIT_ICON : TEXAS_ICON}
      </button>
    </div>
  );
}

export function MapCredits({ host }) {
  return (
    <div className="map-credits">
      {ATTRIBUTION[host].map(([name, href]) => (
        <a key={name} href={href} target="_blank" rel="noopener noreferrer">{name}</a>
      ))}
    </div>
  );
}

/**
 * The EPA dots once more, for the keyboard and for screen readers: the map itself
 * is a picture to them. Nobody sees these buttons; the dot's label opens on the
 * map while its button has the focus. `dots` is a list of {id, tip, at: [lng, lat]}.
 */
export function DotButtons({ dots, label, onFocus, onBlur, onPick }) {
  if (!dots.length) return null;
  return (
    <div className="visually-hidden" role="group" aria-label={label}>
      {dots.map((dot) => (
        <button key={dot.id} type="button" onFocus={() => onFocus(dot)} onBlur={onBlur} onClick={() => onPick(dot)}>
          {[dot.tip.title, ...dot.tip.lines].join(". ")}
        </button>
      ))}
    </div>
  );
}

/** The label of a dot or a ZIP code. MapGL moves it by its ref. */
export function MapTip({ tip, domRef }) {
  return (
    <div ref={domRef} className="map-tip-anchor">
      {tip && (
        <div className="map-tip" key={tip.key}>
          <div className="map-tip-title">{tip.title}</div>
          {tip.lines.map((line) => <div className="map-tip-line" key={line}>{line}</div>)}
        </div>
      )}
    </div>
  );
}
