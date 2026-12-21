import { useEffect, useId, useMemo, useRef, useState } from "react";
import { t } from "../../i18n";
import {
  EVENT_ID_RE,
  ORANGE_NOWCAST,
  alertsSearch,
  clampIndex,
  hexToRgba,
  isolatedPoints,
  layoutEventLabels,
  leadHours,
  lineRuns,
  nearestIndex,
  normalizeReplay,
  nowcastAxis,
  nowcastColorRuns,
  offsetLabel,
  offsetTicks,
  replayFrame,
  replayHourTime,
  wholePercent,
} from "./alertsUtils.js";
import { startReplayLoad } from "./alertsLoaders.js";

const API_BASE = import.meta.env.VITE_API_URL || "";
/** One hour of the event per second of playback. */
const STEP_MS = 1000;
/** Replays already loaded this session, by event id. */
const replayCache = new Map();

// ── Chart geometry, in SVG units (the sidebar column is 356 px wide) ────────
const W = 356;
const PAD_L = 34;
const PAD_R = 14;
const PLOT_W = W - PAD_L - PAD_R;
const TITLE1_Y = 11;
const LABEL_ROW_Y = [31, 44];
const P1 = { top: 52, bottom: 172 }; // NowCast panel
const TITLE2_Y = 193;
const P2 = { top: 202, bottom: 270 }; // probability panel
const XTICK_Y = 285;
const XTITLE_Y = 301;
const H = 308;

// Colors: official AQI colors come from the data; everything else is the
// app's palette (App.css). Text always uses the text colors, never a series color.
const ACCENT = "#38bdf8";
const ORANGE = "#FF7E00";
const SURFACE = "#0a1020";
const NO_READING = "#475569";
const TEXT = "#f1f5f9";
const TEXT_MUTED = "rgba(226, 232, 240, 0.62)";
const GRID = "rgba(148, 163, 184, 0.14)";
const CURSOR = "rgba(255, 255, 255, 0.55)";

const r1 = (v) => Math.round(v * 10) / 10;

function BackLink({ lang, href, onBack }) {
  return (
    <a
      className="back-btn alerts-back"
      href={href}
      onClick={(e) => {
        // A plain click stays in the page; a modified click (new tab or
        // window) follows the link as usual.
        if (!onBack || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        e.preventDefault();
        onBack();
      }}
    >
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <line x1="19" y1="12" x2="5" y2="12" />
        <polyline points="12 19 5 12 12 5" />
      </svg>
      <span>{t(lang, "alerts.replay.back")}</span>
    </a>
  );
}

/**
 * Two stacked panels on one time axis (never a dual axis): the NowCast at
 * the sensor, colored by each hour's AQI category, over the calibrated
 * chance of orange in the next 3 hours with the alert threshold. The played
 * part is drawn bright and the rest faint; a cursor marks the current hour.
 * Pressing or dragging on the chart picks an hour.
 */
function ReplayChart({ replay, frame, lang, onScrub }) {
  const R = (key, ...args) => t(lang, `alerts.replay.${key}`, ...args);
  const uid = useId().replace(/:/g, "");
  const svgRef = useRef(null);
  const draggingRef = useRef(false);
  const { hours } = replay;
  const minOff = hours[0].offsetH;
  const maxOff = hours[hours.length - 1].offsetH;
  const span = Math.max(1, maxOff - minOff);

  const geometry = useMemo(() => {
    const axis = nowcastAxis(hours);
    const x = (off) => PAD_L + ((off - minOff) / span) * PLOT_W;
    const yN = (v) => P1.bottom - (Math.min(Math.max(v, 0), axis.max) / axis.max) * (P1.bottom - P1.top);
    const yP = (p) => P2.bottom - Math.min(Math.max(p, 0), 1) * (P2.bottom - P2.top);
    const path = (pts, y) => pts.map(([o, v], i) => `${i ? "L" : "M"}${r1(x(o))} ${r1(y(v))}`).join("");
    const colorAt = (off) => hours.find((h) => h.offsetH === off)?.category?.color ?? NO_READING;
    const fa = replay.firstAlert >= 0 ? hours[replay.firstAlert] : null;
    const on = replay.onset >= 0 ? hours[replay.onset] : null;
    const events = [];
    if (fa) events.push({ key: "alert", x: x(fa.offsetH), text: R("alert_sent"), color: ACCENT });
    if (on) events.push({ key: "onset", x: x(on.offsetH), text: R("onset"), color: ORANGE });
    const colorOf = Object.fromEntries(events.map((e) => [e.key, e.color]));
    return {
      axis,
      x,
      yN,
      yP,
      ncRuns: nowcastColorRuns(hours).map((run) => ({ ...run, d: path(run.points, yN) })),
      ncDots: isolatedPoints(hours, "nowcast").map(([o, v]) => ({ o, v, color: colorAt(o) })),
      pRuns: lineRuns(hours, "prob").filter((run) => run.length > 1).map((run) => path(run, yP)),
      pDots: isolatedPoints(hours, "prob"),
      labels: layoutEventLabels(events, W).map((l) => ({ ...l, color: colorOf[l.key] })),
      fa,
      on,
      ticks: offsetTicks(minOff, maxOff, 3),
    };
  }, [replay, hours, minOff, maxOff, span, lang]); // R depends only on lang

  const { axis, x, yN, yP, ncRuns, ncDots, pRuns, pDots, labels, fa, on, ticks } = geometry;
  const hour = hours[frame];
  const cx = x(hour.offsetH);
  const clipId = `${uid}-played`;
  const lead = leadHours(replay);

  const frameAt = (clientX) => {
    const rect = svgRef.current?.getBoundingClientRect();
    if (!rect || !rect.width) return null;
    const vx = ((clientX - rect.left) / rect.width) * W;
    return nearestIndex(hours, minOff + ((vx - PAD_L) / PLOT_W) * span);
  };
  const scrubTo = (clientX) => {
    const i = frameAt(clientX);
    if (i != null) onScrub(i);
  };

  const lines = (
    <>
      {ncRuns.map((run) => (
        <path key={run.key} d={run.d} fill="none" stroke={run.color} strokeWidth="2.25" strokeLinecap="round" strokeLinejoin="round" />
      ))}
      {ncDots.map((d, i) => (
        <circle key={`nd${i}`} cx={r1(x(d.o))} cy={r1(yN(d.v))} r="2.5" fill={d.color} />
      ))}
      {pRuns.map((d, i) => (
        <path key={`p${i}`} d={d} fill="none" stroke={ACCENT} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
      ))}
      {pDots.map(([o, p], i) => (
        <circle key={`pd${i}`} cx={r1(x(o))} cy={r1(yP(p))} r="2.5" fill={ACCENT} />
      ))}
    </>
  );

  // Marker lines run from their label down each panel, with a gap where the
  // probability panel's title sits.
  const markerTop = (row) => LABEL_ROW_Y[row] + 5;

  return (
    <svg
      ref={svgRef}
      viewBox={`0 0 ${W} ${H}`}
      role="img"
      aria-labelledby={`${uid}-title`}
      aria-describedby={`${uid}-desc`}
      onPointerDown={(e) => {
        if (e.pointerType === "mouse" && e.button !== 0) return;
        draggingRef.current = true;
        e.currentTarget.setPointerCapture?.(e.pointerId);
        scrubTo(e.clientX);
      }}
      onPointerMove={(e) => {
        if (draggingRef.current) scrubTo(e.clientX);
      }}
      onPointerUp={() => { draggingRef.current = false; }}
      onPointerCancel={() => { draggingRef.current = false; }}
    >
      <title id={`${uid}-title`}>{R("chart_title")}</title>
      <desc id={`${uid}-desc`}>{R("chart_desc", -minOff, maxOff, lead)}</desc>
      <defs>
        <clipPath id={clipId}>
          <rect x="0" y="0" width={r1(cx + 1)} height={H} />
        </clipPath>
      </defs>

      {/* Panel titles */}
      <text x="0" y={TITLE1_Y} fontSize="10.5" fontWeight="600" fill={TEXT}>{R("nowcast_panel")}</text>
      <text x="0" y={TITLE2_Y} fontSize="10.5" fontWeight="600" fill={TEXT}>{R("prob_panel")}</text>

      {/* Grid and y axes */}
      {axis.ticks.map((v) => (
        <g key={`gn${v}`}>
          <line x1={PAD_L} x2={W - PAD_R} y1={r1(yN(v))} y2={r1(yN(v))} stroke={GRID} strokeWidth="1" />
          <text x={PAD_L - 6} y={r1(yN(v) + 3)} fontSize="9.5" textAnchor="end" fill={TEXT_MUTED}>{v}</text>
        </g>
      ))}
      {[0, 0.5, 1].map((p) => (
        <g key={`gp${p}`}>
          <line x1={PAD_L} x2={W - PAD_R} y1={r1(yP(p))} y2={r1(yP(p))} stroke={GRID} strokeWidth="1" />
          <text x={PAD_L - 6} y={r1(yP(p) + 3)} fontSize="9.5" textAnchor="end" fill={TEXT_MUTED}>{`${p * 100}%`}</text>
        </g>
      ))}

      {/* Reference lines: orange starts at 35.5; the alert threshold */}
      <line x1={PAD_L} x2={W - PAD_R} y1={r1(yN(ORANGE_NOWCAST))} y2={r1(yN(ORANGE_NOWCAST))} stroke={TEXT_MUTED} strokeWidth="1.5" strokeDasharray="6 4" />
      <text x={PAD_L + 4} y={r1(yN(ORANGE_NOWCAST) - 5)} fontSize="9.5" fill={TEXT_MUTED}>{R("orange_line")}</text>
      {replay.threshold != null && (
        <>
          <line x1={PAD_L} x2={W - PAD_R} y1={r1(yP(replay.threshold))} y2={r1(yP(replay.threshold))} stroke={TEXT_MUTED} strokeWidth="1.5" strokeDasharray="6 4" />
          <text x={PAD_L + 4} y={r1(yP(replay.threshold) - 5)} fontSize="9.5" fill={TEXT_MUTED}>{R("threshold_line", wholePercent(replay.threshold))}</text>
        </>
      )}

      {/* Event markers with their labels */}
      {labels.map((l) => (
        <g key={l.key}>
          <line x1={r1(l.x)} x2={r1(l.x)} y1={markerTop(l.row)} y2={P1.bottom} stroke={l.color} strokeWidth="1.5" opacity="0.85" />
          <line x1={r1(l.x)} x2={r1(l.x)} y1={P2.top} y2={P2.bottom} stroke={l.color} strokeWidth="1.5" opacity="0.85" />
          <text x={r1(l.labelX)} y={LABEL_ROW_Y[l.row]} fontSize="10" fontWeight="600" textAnchor={l.anchor} fill={TEXT}>{l.text}</text>
        </g>
      ))}

      {/* The lines: faint ahead of the cursor, bright behind it */}
      <g opacity="0.22">{lines}</g>
      <g clipPath={`url(#${clipId})`}>{lines}</g>

      {/* Event points on the lines */}
      {fa?.prob != null && (
        <circle cx={r1(x(fa.offsetH))} cy={r1(yP(fa.prob))} r="5" fill={ACCENT} stroke={SURFACE} strokeWidth="2" />
      )}
      {on?.nowcast != null && (
        <circle cx={r1(x(on.offsetH))} cy={r1(yN(on.nowcast))} r="5" fill={ORANGE} stroke={SURFACE} strokeWidth="2" />
      )}

      {/* X axis */}
      {ticks.map((v) => (
        <g key={`t${v}`}>
          <line x1={r1(x(v))} x2={r1(x(v))} y1={P2.bottom} y2={P2.bottom + 4} stroke={TEXT_MUTED} strokeWidth="1" />
          <text x={r1(x(v))} y={XTICK_Y} fontSize="9.5" textAnchor="middle" fill={TEXT_MUTED}>{offsetLabel(v)}</text>
        </g>
      ))}
      <text x={PAD_L + PLOT_W / 2} y={XTITLE_Y} fontSize="9.5" textAnchor="middle" fill={TEXT_MUTED}>{R("x_axis")}</text>

      {/* Cursor at the current hour */}
      <line x1={r1(cx)} x2={r1(cx)} y1={P1.top} y2={P1.bottom} stroke={CURSOR} strokeWidth="1" />
      <line x1={r1(cx)} x2={r1(cx)} y1={P2.top} y2={P2.bottom} stroke={CURSOR} strokeWidth="1" />
      {hour.nowcast != null && (
        <circle cx={r1(cx)} cy={r1(yN(hour.nowcast))} r="4.5" fill={hour.category?.color ?? NO_READING} stroke={SURFACE} strokeWidth="2" />
      )}
      {hour.prob != null && (
        <circle cx={r1(cx)} cy={r1(yP(hour.prob))} r="4.5" fill={ACCENT} stroke={SURFACE} strokeWidth="2" />
      )}
    </svg>
  );
}

/**
 * Plays a normalized replay (normalizeReplay) hour by hour: play, pause and
 * a slider over the hours, the chart, a big sensor dot in the current hour's
 * AQI color, the current hour as text, the two events in words and a table
 * of every hour. Every time shown is the end of its hour, when that hour's
 * reading was complete (replayHourTime), as with the live tab's "Since" time
 * and the improving email's time.
 * Exported for tests; AlertReplay loads the file first.
 */
export function ReplayPlayer({ replay, lang = "en", initialFrame = 0, onBack, backHref = "?tab=alerts" }) {
  const R = (key, ...args) => t(lang, `alerts.replay.${key}`, ...args);
  const A = (key, ...args) => t(lang, `alerts.${key}`, ...args);
  const n = replay.hours.length;
  const [frame, setFrame] = useState(() => clampIndex(initialFrame, n));
  const [playing, setPlaying] = useState(false);

  useEffect(() => {
    if (!playing) return undefined;
    if (frame >= n - 1) {
      setPlaying(false);
      return undefined;
    }
    const id = setTimeout(() => setFrame((f) => Math.min(n - 1, f + 1)), STEP_MS);
    return () => clearTimeout(id);
  }, [playing, frame, n]);

  const f = replayFrame(replay, frame);
  const hour = f.hour;
  const atEnd = frame >= n - 1;
  const time = replayHourTime(hour, lang);
  const rel = R("relative", hour.offsetH);
  const title = (lang === "es" ? replay.titleEs ?? replay.title : replay.title ?? replay.titleEs) ?? R("chart_title");
  const lead = leadHours(replay);
  const reason = f.reason ? R(`reason.${f.reason}`) : null;
  const pct = wholePercent(hour.prob);
  const dotColor = hour.category?.color ?? NO_READING;
  const fa = replay.firstAlert >= 0 ? replay.hours[replay.firstAlert] : null;
  const on = replay.onset >= 0 ? replay.hours[replay.onset] : null;

  const togglePlay = () => {
    if (playing) {
      setPlaying(false);
      return;
    }
    if (atEnd) setFrame(0);
    setPlaying(true);
  };
  const scrub = (i) => {
    setPlaying(false);
    setFrame(clampIndex(i, n));
  };

  let alertText = R("alert_not_yet");
  if (f.isAlertHour) alertText = reason ? R("alert_sent_reason", reason) : R("alert_sent");
  else if (f.alertSent) alertText = R("alert_already");

  return (
    <div className="alerts-replay">
      <div className="alerts-replay-head">
        <BackLink lang={lang} href={backHref} onBack={onBack} />
        <p className="alerts-kicker">{R("kicker")}</p>
        <h2 className="alerts-replay-title">{title}</h2>
        {lead != null && <p className="alerts-text">{R("lead", lead)}</p>}
      </div>

      <div className="alerts-stage">
        <div className="alerts-bigdot-wrap">
          <div
            className={`alerts-bigdot${f.isAlertHour ? " is-alert-hour" : ""}`}
            style={{ "--dot": dotColor, "--dot-glow": hexToRgba(dotColor, 0.45) ?? "transparent" }}
            aria-hidden="true"
          />
          {replay.sensorIndex != null && (
            <div className="alerts-bigdot-label">{R("sensor_label", replay.sensorIndex)}</div>
          )}
        </div>
        {/* Announced when paused or moved by hand; silent while playing. */}
        <div className="alerts-readout" aria-live={playing ? "off" : "polite"} aria-atomic="true">
          <div className="alerts-readout-time">{`${time} · ${rel}`}</div>
          <div className="alerts-readout-value">
            {hour.nowcast != null ? R("nowcast_value", hour.nowcast.toFixed(1)) : R("no_reading")}
          </div>
          {hour.category && (
            <div className="alerts-readout-cat">
              {A(`category.${hour.category.key}`)}
              {hour.aqi != null ? ` · ${A("aqi", hour.aqi)}` : ""}
            </div>
          )}
          <div className="alerts-readout-chance">
            {R("chance_value", pct != null ? `${pct}%` : R("chance_missing"))}
          </div>
          <div className={`alerts-readout-alert${f.alertSent ? " is-sent" : ""}`}>
            <span className="alerts-dot" aria-hidden="true" />
            <span>{alertText}</span>
          </div>
        </div>
      </div>

      <figure className="alerts-chart">
        <ReplayChart replay={replay} frame={f.index} lang={lang} onScrub={scrub} />
      </figure>

      <div className="alerts-controls">
        <button
          type="button"
          className="alerts-btn-primary alerts-play"
          onClick={togglePlay}
          aria-label={playing ? R("pause") : atEnd ? R("play_again") : R("play")}
        >
          {playing ? (
            <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
              <rect x="6" y="5" width="4" height="14" rx="1" />
              <rect x="14" y="5" width="4" height="14" rx="1" />
            </svg>
          ) : atEnd ? (
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <polyline points="1 4 1 10 7 10" />
              <path d="M3.5 15a9 9 0 1 0 2.1-9.4L1 10" />
            </svg>
          ) : (
            <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
              <path d="M7 4.5v15a1 1 0 0 0 1.5.86l12.5-7.5a1 1 0 0 0 0-1.72L8.5 3.64A1 1 0 0 0 7 4.5z" />
            </svg>
          )}
        </button>
        <input
          type="range"
          className="alerts-range"
          min={0}
          max={n - 1}
          step={1}
          value={f.index}
          onChange={(e) => scrub(Number(e.target.value))}
          aria-label={R("slider_label")}
          aria-valuetext={R("slider_value", time, rel)}
          style={{ "--pct": `${(f.index / Math.max(1, n - 1)) * 100}%` }}
        />
      </div>

      {(fa || on) && (
        <ul className="alerts-events">
          {fa && (
            <li>
              <span className="alerts-dot" style={{ background: ACCENT }} aria-hidden="true" />
              <span>
                <strong>{R("alert_sent")}</strong>
                {` · ${replayHourTime(fa, lang)}`}
                {(fa.reason ?? replay.firstAlertReason) ? `: ${R(`reason.${fa.reason ?? replay.firstAlertReason}`)}` : ""}
              </span>
            </li>
          )}
          {on && (
            <li>
              <span className="alerts-dot" style={{ background: ORANGE }} aria-hidden="true" />
              <span>
                <strong>{R("onset")}</strong>
                {` · ${replayHourTime(on, lang)}`}
              </span>
            </li>
          )}
        </ul>
      )}

      <details className="alerts-table-wrap">
        <summary>{R("table_toggle")}</summary>
        <div className="alerts-table-scroll">
          <table className="alerts-table">
            <caption className="alerts-sr-only">{title}</caption>
            <thead>
              <tr>
                <th scope="col">{R("table.time")}</th>
                <th scope="col">{R("table.nowcast")}</th>
                <th scope="col">{R("table.category")}</th>
                <th scope="col">{R("table.chance")}</th>
                <th scope="col">{R("table.alert")}</th>
              </tr>
            </thead>
            <tbody>
              {replay.hours.map((h, i) => (
                <tr key={`${i}:${h.offsetH}`} aria-current={i === f.index ? "true" : undefined}>
                  <td>{replayHourTime(h, lang)}</td>
                  <td>{h.nowcast != null ? h.nowcast.toFixed(1) : R("table_missing")}</td>
                  <td>
                    {h.category ? (
                      <>
                        <span className="alerts-dot" style={{ background: h.category.color }} aria-hidden="true" />
                        {A(`category.${h.category.key}`)}
                      </>
                    ) : R("table_missing")}
                  </td>
                  <td>{h.prob != null ? `${wholePercent(h.prob)}%` : R("table_missing")}</td>
                  <td>{h.alert ? R("table_sent") : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
      <p className="alerts-hint">{R("times_note")}</p>
    </div>
  );
}

/**
 * Replay mode of the Alerts tab (?replay=<event_id>): loads
 * GET /api/alerts/replay/<id> with startReplayLoad (waiting calmly while the
 * backend wakes up, each request limited to 90 seconds), then plays it with
 * ReplayPlayer.
 */
export default function AlertReplay({ eventId, lang = "en", onBack }) {
  const R = (key, ...args) => t(lang, `alerts.replay.${key}`, ...args);
  const validId = typeof eventId === "string" && EVENT_ID_RE.test(eventId);
  const [state, setState] = useState(() => {
    if (!validId) return { phase: "not_found", replay: null };
    const cached = replayCache.get(eventId);
    return cached ? { phase: "ready", replay: cached } : { phase: "loading", replay: null };
  });
  const [attempt, setAttempt] = useState(0); // bumped by "Try again"

  useEffect(() => {
    if (!validId) {
      setState({ phase: "not_found", replay: null });
      return undefined;
    }
    const cached = replayCache.get(eventId);
    if (cached) {
      setState({ phase: "ready", replay: cached });
      return undefined;
    }
    // Returns the function that stops it when the id changes or the tab closes.
    return startReplayLoad({
      url: `${API_BASE}/api/alerts/replay/${encodeURIComponent(eventId)}`,
      normalize: normalizeReplay,
      onState: (next) => {
        if (next.phase === "ready") replayCache.set(eventId, next.replay);
        setState(next);
      },
    });
  }, [eventId, validId, attempt]);

  const backHref = typeof window === "undefined" ? "?tab=alerts" : alertsSearch(window.location.search, { open: true }) || "?tab=alerts";

  if (state.phase === "ready" && state.replay) {
    return <ReplayPlayer replay={state.replay} lang={lang} onBack={onBack} backHref={backHref} />;
  }

  return (
    <div className="alerts-replay">
      <BackLink lang={lang} href={backHref} onBack={onBack} />
      <div role="status" aria-live="polite">
        {(state.phase === "loading" || state.phase === "waking") && (
          <div className="alerts-banner alerts-banner-flush">
            <span className="alerts-spinner" aria-hidden="true" />
            <span>{R(state.phase === "waking" ? "waking" : "loading")}</span>
          </div>
        )}
        {state.phase === "not_found" && (
          <div className="alerts-banner alerts-banner-flush"><span>{R("not_found")}</span></div>
        )}
        {state.phase === "unavailable" && (
          <div className="alerts-banner alerts-banner-flush">
            <span>{R("unavailable")}</span>
            <button type="button" className="alerts-btn" onClick={() => setAttempt((k) => k + 1)}>
              {t(lang, "alerts.retry")}
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
