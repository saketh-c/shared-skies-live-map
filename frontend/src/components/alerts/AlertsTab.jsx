import { useCallback, useContext, useEffect, useId, useRef, useState } from "react";
import { LanguageContext } from "../../App";
import { t } from "../../i18n";
import { localStamp } from "../../utils/time.js";
import zipIndex from "../../data/alerts_zip_index.json";
import AlertSignup from "./AlertSignup.jsx";
import AlertReplay from "./AlertReplay.jsx";
import {
  AIRNOW_URL,
  ALERT_LEVEL_COLORS,
  activeAlerts,
  alertsSearch,
  distanceNoteKm,
  formatMiles,
  isStale,
  normalizeStatus,
  readAlertsParams,
  statusView,
  updatedAgo,
  validateZip,
  zipEntry,
  zipHighlight,
  zipName,
} from "./alertsUtils.js";
import { createStatusPoller } from "./alertsLoaders.js";
import "./alerts.css";

const API_BASE = import.meta.env.VITE_API_URL || "";
const STATUS_URL = `${API_BASE}/api/alerts/status`;
const ZIP_COUNT = Object.keys(zipIndex?.zips ?? {}).length;

// The tab unmounts whenever another tab opens; these survive the switch.
const memory = { zip: null, replay: null, status: null, statusAt: 0 };

let late = null;
/** Keeps the URL in step with the tab (?tab=alerts&zip=..., ?replay=...). */
function replaceSearch(state, tries = 5) {
  clearTimeout(late);
  // On phones the open search box has an entry of its own in the history (App.jsx). Closing it takes a moment, and the
  // address belongs to the entry below.
  if (tries && window.history.state?.search) {
    late = setTimeout(replaceSearch, 100, state, tries - 1);
    return;
  }
  try {
    const { pathname, search, hash } = window.location;
    const next = alertsSearch(search, state);
    if (next !== search) window.history.replaceState(window.history.state, "", `${pathname}${next}${hash}`);
  } catch (e) {
    // The URL is a convenience; never break the tab over it.
  }
}

/** A deep link (?tab=alerts&zip=, ?replay=) wins over what the tab remembered. */
function initialView() {
  const params = readAlertsParams(window.location.search);
  if (!params.open) {
    return { zip: memory.zip, input: memory.zip ?? "", error: null, replay: memory.replay };
  }
  const check = params.zip ? validateZip(params.zip, zipIndex) : null;
  return {
    zip: check?.ok ? check.zip : null,
    input: params.zip ?? "",
    error: check && !check.ok ? { code: check.error, zip: check.zip } : null,
    replay: params.replay,
  };
}

/**
 * GET /api/alerts/status through createStatusPoller (alertsLoaders.js):
 * polled every 5 minutes while the tab is open and visible, each request
 * limited to 90 seconds. While the backend wakes up the phase goes loading ->
 * waking -> unavailable, retrying with back-off all along; a 404 means this
 * backend has no alerts service, so it stops there. The last good status is
 * kept, in `memory` across tab switches.
 */
function useAlertStatus() {
  const [status, setStatus] = useState(memory.status);
  const [phase, setPhase] = useState(memory.status ? "ready" : "loading");
  const pollerRef = useRef(null);

  useEffect(() => {
    const poller = createStatusPoller({
      url: STATUS_URL,
      memory,
      normalize: normalizeStatus,
      onStatus: setStatus,
      onPhase: setPhase,
      // Hidden pages do not poll; the visibility handler picks it up again.
      isHidden: () => document.hidden,
    });
    pollerRef.current = poller;
    poller.start();
    const onVisibility = () => {
      if (document.hidden) poller.pause();
      else poller.resume();
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      poller.stop();
      if (pollerRef.current === poller) pollerRef.current = null;
    };
  }, []);

  const retry = useCallback(() => pollerRef.current?.retry(), []);

  return { status, phase, retry };
}

/** The current time, refreshed every minute and whenever `dep` changes. */
function useNow(dep) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), 60 * 1000);
    return () => clearInterval(id);
  }, [dep]);
  return now;
}

/** "West Dallas · 75212" for a neighborhood we can name, else "ZIP 75216". */
function zipTitle(entry, zip, lang) {
  const name = zipName(entry, lang);
  return name ? t(lang, "alerts.zip_named", name, zip) : t(lang, "alerts.zip_unnamed", zip);
}

function ExternalIcon() {
  return (
    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M14 4h6v6" />
      <path d="M20 4l-9 9" />
      <path d="M19 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h5" />
    </svg>
  );
}

function AirNowLink({ lang }) {
  return (
    <a className="alerts-link" href={AIRNOW_URL} target="_blank" rel="noopener noreferrer">
      {t(lang, "alerts.airnow_link")}
      <span className="alerts-sr-only"> {t(lang, "alerts.new_tab")}</span>
      <ExternalIcon />
    </a>
  );
}

function ActiveAlert({ alert, lang, now }) {
  const A = (key, ...args) => t(lang, `alerts.${key}`, ...args);
  const since = alert.since ? localStamp(alert.since, lang, now) : null;
  const meta = [alert.kind ? A(`kind.${alert.kind}`) : null, since ? A("since", since) : null]
    .filter(Boolean)
    .join(" · ");
  return (
    <div className="alerts-alert" style={{ "--level-color": ALERT_LEVEL_COLORS[alert.level] }}>
      <span className="alerts-alert-icon" aria-hidden="true">
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" aria-hidden="true">
          <line x1="12" y1="6" x2="12" y2="13" />
          <circle cx="12" cy="18" r="0.6" fill="currentColor" />
        </svg>
      </span>
      <div>
        <div className="alerts-alert-title">{A("active_title")}</div>
        <div className="alerts-alert-level">{A(`level.${alert.level}`)}</div>
        {meta && <div className="alerts-alert-meta">{meta}</div>}
      </div>
    </div>
  );
}

function NoData({ reason, updatedAt, lang, now }) {
  const A = (key, ...args) => t(lang, `alerts.${key}`, ...args);
  const why = reason === "stale" ? A("no_data_stale")
    : reason === "unavailable" ? "" // the banner above says so
      : A("no_data_body");
  return (
    <div className="alerts-nodata">
      <div className="alerts-nodata-title">{A("no_data_title")}</div>
      <p className="alerts-text">{`${why} ${A("no_data_airnow")}`.trim()}</p>
      <div><AirNowLink lang={lang} /></div>
      {reason === "stale" && updatedAt && (
        <p className="alerts-hint">{`${A("updated_label")}: ${localStamp(updatedAt, lang, now) ?? ""}`}</p>
      )}
    </div>
  );
}

function CurrentStatus({ view, lang, now }) {
  const A = (key, ...args) => t(lang, `alerts.${key}`, ...args);
  const ago = updatedAgo(view.updatedAt, now);
  return (
    <>
      <div className="alerts-cat">
        <span className="alerts-cat-swatch" style={{ background: view.category.color }} aria-hidden="true" />
        <div>
          <div className="alerts-cat-name">{A(`category.${view.category.key}`)}</div>
          {view.aqi != null && <div className="alerts-cat-aqi">{A("aqi", view.aqi)}</div>}
        </div>
      </div>
      <dl className="alerts-facts">
        <div className="alerts-fact">
          {/* The NowCast is the highest over the sensors with a current reading. */}
          <dt>{A("nowcast_note", Math.max(1, view.freshSensors), view.sensors.length)}</dt>
          <dd>
            {view.nowcast.toFixed(1)} <span className="alerts-fact-unit">µg/m³</span>
          </dd>
        </div>
        <div className="alerts-fact">
          <dt>{A("chance_label")}</dt>
          <dd>
            {view.chance
              ? A("chance_value", view.chance.pct, view.chance.bound)
              : <span className="alerts-fact-unit">{A("chance_none")}</span>}
          </dd>
        </div>
        <div className="alerts-fact">
          <dt>{A("updated_label")}</dt>
          <dd>
            <time dateTime={view.updatedAt}>{localStamp(view.updatedAt, lang, now)}</time>
            {ago && <small>{t(lang, ago.key, ago.n)}</small>}
          </dd>
        </div>
      </dl>
      {view.sensors.length > 0 && (
        <div>
          <div className="alerts-kicker">{A("sensors_label")}</div>
          <ul className="alerts-sensors">
            {view.sensors.map((s) => (
              <li key={s.id}>
                <span>{A("sensor_name", s.id)}</span>
                <span>{s.fresh && s.nowcast != null ? `${s.nowcast.toFixed(1)} µg/m³` : A("sensor_no_reading")}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </>
  );
}

/** The status of one ZIP code: AQI color and name, NowCast, chance of orange, update time, any alert. */
function StatusCard({ zip, status, phase, now, lang, headingRef, onShowSensors }) {
  const A = (key, ...args) => t(lang, `alerts.${key}`, ...args);
  const titleId = useId();
  const entry = zipEntry(zipIndex, zip);
  const view = status ? statusView(status.zips[zip], entry, now, status.updatedAt) : null;
  const distanceKm = view ? view.distanceKm : distanceNoteKm(entry, null);
  const color = view?.kind === "ok" ? view.category.color : "transparent";

  let body;
  if (view?.kind === "ok") body = <CurrentStatus view={view} lang={lang} now={now} />;
  else if (view) body = <NoData reason={view.reason} updatedAt={view.updatedAt} lang={lang} now={now} />;
  else if (phase === "unavailable") body = <NoData reason="unavailable" lang={lang} now={now} />;
  else {
    body = (
      <div className="alerts-skeleton" aria-hidden="true">
        <div className="skeleton sk-h" style={{ width: "70%" }} />
        <div className="skeleton sk-h" style={{ width: "45%" }} />
        <div className="skeleton sk-card" style={{ height: 48 }} />
      </div>
    );
  }

  return (
    <section className="alerts-card" style={{ "--cat-color": color }} aria-labelledby={titleId}>
      <h3 className="alerts-card-title" id={titleId} ref={headingRef} tabIndex={-1}>
        {zipTitle(entry, zip, lang)}
      </h3>
      {view?.activeAlert && <ActiveAlert alert={view.activeAlert} lang={lang} now={now} />}
      {body}
      {distanceKm != null && (
        <p className="alerts-note">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <circle cx="12" cy="12" r="9" />
            <line x1="12" y1="11" x2="12" y2="16.5" />
            <circle cx="12" cy="7.6" r="0.6" fill="currentColor" />
          </svg>
          <span>{A("distance_note", formatMiles(distanceKm))}</span>
        </p>
      )}
      <div>
        <button type="button" className="alerts-btn" onClick={onShowSensors}>
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M12 21s-7-6.2-7-11.5a7 7 0 0 1 14 0C19 14.8 12 21 12 21z" />
            <circle cx="12" cy="9.5" r="2.5" />
          </svg>
          {A("show_on_map")}
        </button>
      </div>
    </section>
  );
}

/**
 * The Alerts tab: what Shared Skies Alerts does, the sign-up form, a ZIP
 * code lookup with that ZIP's current status, and the ZIP codes with an
 * active alert. With ?replay=<event_id> it plays a past event instead.
 * `onShowSensors(highlight)` switches to the map with a ZIP's sensors shown.
 * While the tab is open the map shows the covered ZIP codes: `mapZip` is the
 * last one clicked there ({zip, n}, or null), and `onZipSelect(zip)` tells the
 * map which one is looked up here.
 */
export default function AlertsTab({ onShowSensors, mapZip = null, onZipSelect }) {
  const { lang, setLang } = useContext(LanguageContext);
  const A = (key, ...args) => t(lang, `alerts.${key}`, ...args);
  const [init] = useState(initialView);
  const [selectedZip, setSelectedZip] = useState(init.zip);
  const [zipInput, setZipInput] = useState(init.input);
  const [inputError, setInputError] = useState(init.error);
  const [replayId, setReplayId] = useState(init.replay);
  const [signupOpen, setSignupOpen] = useState(false);
  const [focusTick, setFocusTick] = useState(0);
  const [scrollTick, setScrollTick] = useState(0);
  const { status, phase, retry } = useAlertStatus();
  const now = useNow(status);

  const uid = useId().replace(/:/g, "");
  const ids = {
    signup: `${uid}-signup`,
    lookup: `${uid}-lookup`,
    input: `${uid}-zip`,
    inputNote: `${uid}-zip-note`,
    inputError: `${uid}-zip-error`,
    active: `${uid}-active`,
  };
  const ctaRef = useRef(null);
  const cardHeadingRef = useRef(null);
  const cardRef = useRef(null);
  const focusCtaRef = useRef(false);

  useEffect(() => {
    memory.zip = selectedZip;
    memory.replay = replayId;
    replaceSearch({ open: true, zip: selectedZip, replay: replayId });
  }, [selectedZip, replayId]);
  // Leaving the tab takes its parameters out of the URL.
  useEffect(() => () => replaceSearch({ open: false }), []);

  useEffect(() => { onZipSelect?.(selectedZip); }, [selectedZip, onZipSelect]);

  useEffect(() => {
    if (focusTick) cardHeadingRef.current?.focus();
  }, [focusTick]);

  // A ZIP code clicked on the map: show its status and scroll to it, leaving
  // the keyboard focus on the map.
  useEffect(() => {
    if (!mapZip) return;
    setReplayId(null);
    setSelectedZip(mapZip.zip);
    setZipInput(mapZip.zip);
    setInputError(null);
    setScrollTick((n) => n + 1);
  }, [mapZip]);
  useEffect(() => {
    const card = cardRef.current;
    if (!scrollTick || !card) return;
    // "nearest" would leave a card that fills the panel where it is, its name out of sight.
    const nameHidden = card.getBoundingClientRect().top < parseFloat(getComputedStyle(card).scrollMarginTop);
    card.scrollIntoView({ block: nameHidden ? "start" : "nearest" });
  }, [scrollTick]);
  // On small phones the message for a wrong ZIP code would be below the panel's edge.
  // At once: Firefox can drop a smooth scroll halfway.
  useEffect(() => {
    if (inputError) document.getElementById(ids.inputError)?.scrollIntoView({ block: "nearest", behavior: "instant" });
  }, [inputError, ids.inputError]);

  useEffect(() => {
    if (!replayId && focusCtaRef.current) {
      focusCtaRef.current = false;
      ctaRef.current?.focus();
    }
  }, [replayId]);

  const selectZip = (zip, focus) => {
    setSelectedZip(zip);
    setZipInput(zip);
    setInputError(null);
    if (focus) setFocusTick((n) => n + 1);
  };

  const onZipChange = (e) => {
    const value = e.target.value;
    setZipInput(value);
    // A complete Dallas County ZIP shows its status as soon as it is typed;
    // an error stays until the ZIP is fixed or checked again.
    const check = validateZip(value, zipIndex);
    if (check.ok) {
      setSelectedZip(check.zip);
      setInputError(null);
      setScrollTick((n) => n + 1);
    } else if (!value.trim()) {
      setInputError(null);
    }
  };

  const onLookup = (e) => {
    e.preventDefault();
    const check = validateZip(zipInput, zipIndex);
    if (!check.ok) {
      // Keep the ZIP that was checked: the message names it while the user edits.
      setInputError({ code: check.error, zip: check.zip });
      return;
    }
    selectZip(check.zip, true);
  };

  const closeSignup = () => {
    setSignupOpen(false);
    ctaRef.current?.focus();
    ctaRef.current?.closest(".sidebar")?.scrollTo({ top: 0 }); // or the header would cover the button
  };

  const closeReplay = () => {
    focusCtaRef.current = true;
    setReplayId(null);
  };

  const showSensors = () => {
    const highlight = zipHighlight(zipIndex, selectedZip);
    if (highlight) onShowSensors?.(highlight);
  };

  let inputErrorText = null;
  if (inputError?.code === "unknown") inputErrorText = A("err_zip.unknown", inputError.zip);
  else if (inputError) inputErrorText = A(`err_zip.${inputError.code}`);

  const [place, what] = A("tagline").split(" · "); // tablets show only the place
  const statusStale = status ? isStale(status.updatedAt, now) : false;
  const alerts = status && !statusStale ? activeAlerts(status, zipIndex, now) : [];
  const statusAgo = status ? updatedAgo(status.updatedAt, now) : null;

  return (
    <div className="alerts-tab">
      <div className="sidebar-header alerts-header">
        <div className="brand">
          <div className="brand-left">
            <div className="brand-icon" aria-hidden="true">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9" />
                <path d="M10.3 21a1.94 1.94 0 0 0 3.4 0" />
              </svg>
            </div>
            <span className="brand-name">{A("title")}</span>
          </div>
        </div>
        <div className="brand-tagline">{place}<span className="tagline-more"> · {what}</span></div>
        <div className="lang-toggle-wrap">
          <div className="lang-toggle" role="group" aria-label={t(lang, "lang_selector_aria")}>
            <button
              type="button"
              className={`lang-btn ${lang === "en" ? "active" : ""}`}
              onClick={() => setLang("en")}
              aria-pressed={lang === "en"}
            >EN</button>
            <button
              type="button"
              className={`lang-btn ${lang === "es" ? "active" : ""}`}
              onClick={() => setLang("es")}
              aria-pressed={lang === "es"}
            >ES</button>
          </div>
        </div>
      </div>

      {replayId ? (
        <AlertReplay eventId={replayId} lang={lang} onBack={closeReplay} />
      ) : (
        <>
          <div className="alerts-intro">
            <p className="alerts-text">{A("intro")}</p>
            <button
              ref={ctaRef}
              type="button"
              className="alerts-btn-primary alerts-cta"
              aria-expanded={signupOpen}
              aria-controls={signupOpen ? ids.signup : undefined}
              onClick={() => setSignupOpen((v) => !v)}
            >
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <rect x="3" y="5" width="18" height="14" rx="2" />
                <polyline points="3 7 12 13 21 7" />
              </svg>
              {A("get_alerts")}
            </button>
          </div>

          {signupOpen && (
            <AlertSignup
              id={ids.signup}
              lang={lang}
              zipIndex={zipIndex}
              initialZip={selectedZip}
              onClose={closeSignup}
            />
          )}

          <section className="alerts-section" aria-labelledby={ids.lookup}>
            <h2 className="alerts-h2" id={ids.lookup}>{A("lookup_title")}</h2>
            <form className="alerts-lookup-form" onSubmit={onLookup} noValidate>
              <label className="alerts-label" htmlFor={ids.input}>{A("lookup_label")}</label>
              <div className="alerts-lookup-row">
                <input
                  id={ids.input}
                  className="alerts-input alerts-input-zip"
                  type="text"
                  inputMode="numeric"
                  autoComplete="postal-code"
                  maxLength={10}
                  placeholder={A("lookup_placeholder")}
                  value={zipInput}
                  onChange={onZipChange}
                  aria-invalid={inputError ? true : undefined}
                  aria-describedby={inputError ? ids.inputError : ids.inputNote}
                />
                <button type="submit" className="alerts-btn-primary">{A("lookup_button")}</button>
              </div>
              {/* Only errors are announced; the hint is read with the field. */}
              <div aria-live="polite">
                {inputErrorText && <p id={ids.inputError} className="alerts-error">{inputErrorText}</p>}
              </div>
              {!inputErrorText && <p id={ids.inputNote} className="alerts-hint">{A("lookup_hint", ZIP_COUNT)}</p>}
            </form>
          </section>

          {/* Always mounted, so screen readers hear the service waking up. */}
          <div role="status" aria-live="polite">
            {!status && (
              <div className="alerts-banner">
                {phase === "unavailable" ? (
                  <>
                    <span>{A("status_unavailable")}</span>
                    <button type="button" className="alerts-btn" onClick={retry}>{A("retry")}</button>
                  </>
                ) : (
                  <>
                    <span className="alerts-spinner" aria-hidden="true" />
                    <span>{A(phase === "waking" ? "status_waking" : "status_loading")}</span>
                  </>
                )}
              </div>
            )}
          </div>

          {selectedZip && (
            <div className="alerts-card-anchor" ref={cardRef}>
              <StatusCard
                zip={selectedZip}
                status={status}
                phase={phase}
                now={now}
                lang={lang}
                headingRef={cardHeadingRef}
                onShowSensors={showSensors}
              />
            </div>
          )}

          {status && (
            <section className="alerts-section" aria-labelledby={ids.active}>
              <div>
                <h2 className="alerts-h2" id={ids.active}>{A("active_list_title")}</h2>
                {statusAgo && !statusStale && <p className="alerts-hint">{t(lang, statusAgo.key, statusAgo.n)}</p>}
              </div>
              {statusStale ? (
                <>
                  <p className="alerts-text">{`${A("active_unknown")} ${A("no_data_airnow")}`}</p>
                  <div><AirNowLink lang={lang} /></div>
                </>
              ) : alerts.length > 0 ? (
                <ul className="alerts-chips">
                  {alerts.map((a) => (
                    <li key={a.zip}>
                      <button
                        type="button"
                        className="alerts-chip"
                        aria-current={a.zip === selectedZip ? "true" : undefined}
                        title={zipTitle(a.entry, a.zip, lang)}
                        onClick={() => selectZip(a.zip, true)}
                      >
                        <span className="alerts-dot" style={{ background: ALERT_LEVEL_COLORS[a.level] }} aria-hidden="true" />
                        <span className="alerts-chip-zip">{a.zip}</span>
                        <span className="alerts-chip-level">{A(`level_short.${a.level}`)}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="alerts-text">{A("active_none")}</p>
              )}
            </section>
          )}

          <div className="alerts-foot">
            <p>{A("official_note")}</p>
            <p>{A("disclaimer")}</p>
          </div>
        </>
      )}
    </div>
  );
}
