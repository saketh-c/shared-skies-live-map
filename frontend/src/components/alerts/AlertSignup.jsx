import { useEffect, useId, useRef, useState } from "react";
import { t } from "../../i18n";
import {
  ALERT_LEVEL_COLORS,
  LANGUAGE_CHOICES,
  LEVEL_CHOICES,
  MAX_SIGNUP_ZIPS,
  ZIP_LABELS,
  parseZipInput,
  signupErrorCode,
  validateSignup,
} from "./alertsUtils.js";
// A Render free-tier cold start can hold a request for about a minute; the
// status and replay requests have the same limit.
import { REQUEST_TIMEOUT_MS } from "./alertsLoaders.js";

// Same convention as App.jsx: empty in dev (the Vite proxy), the Render URL in production.
const API_BASE = import.meta.env.VITE_API_URL || "";
const SUBSCRIBE_URL = `${API_BASE}/api/alerts/subscribe`;
// An awake server answers at once; past this, say it may be waking up.
const SLOW_AFTER_MS = 5000;
const LEVEL_DOT = { sensitive: ALERT_LEVEL_COLORS.orange, everyone: ALERT_LEVEL_COLORS.red };

/**
 * The "Get air alerts" sign-up form: email, up to 3 Dallas County ZIP codes
 * with labels, email language, alert level, the 18+ checkbox, a honeypot
 * field and the privacy note. Posts to /api/alerts/subscribe and shows "Check
 * your email to confirm" on success. Takes the language and the ZIP index as
 * props (no app context), so it renders on its own in tests.
 */
export default function AlertSignup({ id, lang = "en", zipIndex, initialZip = null, onClose }) {
  const S = (key, ...args) => t(lang, `alerts.signup.${key}`, ...args);
  const A = (key, ...args) => t(lang, `alerts.${key}`, ...args);
  const uid = useId().replace(/:/g, "");
  const idFor = (name) => `${uid}-${name}`;

  const rowSeq = useRef(1);
  const makeRow = (zip = "") => ({ id: rowSeq.current++, zip, label: "" });
  const [email, setEmail] = useState("");
  const [rows, setRows] = useState(() => [makeRow(initialZip ?? "")]);
  const [language, setLanguage] = useState("both");
  const [level, setLevel] = useState("sensitive");
  const [isAdult, setIsAdult] = useState(false);
  const [website, setWebsite] = useState("");
  // Field errors show after the first submit, then follow the edits.
  const [attempted, setAttempted] = useState(false);
  const [phase, setPhase] = useState("idle"); // idle | sending | done
  const [serverError, setServerError] = useState(null);
  const [slow, setSlow] = useState(false);

  // The form opens below the button that opened it: show it, and move the focus into it.
  const titleRef = useRef(null);
  useEffect(() => {
    titleRef.current?.focus({ preventScroll: true });
    titleRef.current?.closest(".alerts-signup")?.scrollIntoView({ block: "start" });
  }, []);

  const emailRef = useRef(null);
  const zipRefs = useRef(new Map());
  const adultRef = useRef(null);
  const addRef = useRef(null);
  const successRef = useRef(null);
  const pendingFocusRef = useRef(null); // a row id, or "add"
  const ctrlRef = useRef(null);
  const aliveRef = useRef(true);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
      ctrlRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    if (phase === "done") successRef.current?.focus();
  }, [phase]);

  // Focus the row just added, or the add button after a row is removed.
  useEffect(() => {
    const target = pendingFocusRef.current;
    if (target == null) return;
    pendingFocusRef.current = null;
    if (target === "add") addRef.current?.focus();
    else zipRefs.current.get(target)?.focus();
  }, [rows]);

  const check = validateSignup({ email, rows, language, level, isAdult, website }, zipIndex);
  const errors = attempted ? check.errors : null;

  const updateRow = (rowId, patch) => {
    setRows((prev) => prev.map((r) => (r.id === rowId ? { ...r, ...patch } : r)));
  };
  const addRow = () => {
    if (rows.length >= MAX_SIGNUP_ZIPS) return;
    const row = makeRow();
    pendingFocusRef.current = row.id;
    setRows((prev) => [...prev, row]);
  };
  const removeRow = (rowId) => {
    pendingFocusRef.current = "add";
    setRows((prev) => (prev.length > 1 ? prev.filter((r) => r.id !== rowId) : prev));
  };

  const focusFirstError = (errs) => {
    if (errs.email) {
      emailRef.current?.focus();
      return;
    }
    const i = errs.zips.findIndex(Boolean);
    if (i >= 0 || errs.zipsGeneral) {
      zipRefs.current.get(rows[Math.max(0, i)]?.id)?.focus();
      return;
    }
    if (errs.isAdult) adultRef.current?.focus();
  };

  const zipErrorText = (code, raw) => {
    if (!code) return null;
    if (code === "unknown") return A("err_zip.unknown", parseZipInput(raw).zip ?? String(raw).trim());
    return A(`err_zip.${code}`);
  };

  async function onSubmit(e) {
    e.preventDefault();
    if (phase === "sending") return;
    setAttempted(true);
    setServerError(null);
    if (!check.ok) {
      focusFirstError(check.errors);
      return;
    }
    setPhase("sending");
    setSlow(false);
    const ctrl = new AbortController();
    ctrlRef.current = ctrl;
    const slowTimer = setTimeout(() => setSlow(true), SLOW_AFTER_MS);
    const timeout = setTimeout(() => ctrl.abort(), REQUEST_TIMEOUT_MS);
    let code = null;
    try {
      const res = await fetch(SUBSCRIBE_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(check.payload),
        signal: ctrl.signal,
      });
      let body = null;
      try { body = await res.json(); } catch (_) { /* not JSON: judged by the status below */ }
      if (!res.ok) code = signupErrorCode(res.status, body);
      else if (body?.ok !== true) code = "server";
    } catch (_) {
      code = "network"; // no answer: offline, a timeout, or a server still waking up
    } finally {
      clearTimeout(slowTimer);
      clearTimeout(timeout);
    }
    if (!aliveRef.current) return;
    ctrlRef.current = null;
    setSlow(false);
    if (code) {
      setServerError(code);
      setPhase("idle");
    } else {
      setPhase("done");
    }
  }

  const startOver = () => {
    setEmail("");
    setRows([makeRow()]);
    setIsAdult(false);
    setWebsite("");
    setAttempted(false);
    setServerError(null);
    setPhase("idle");
    pendingFocusRef.current = null;
    setTimeout(() => emailRef.current?.focus(), 0);
  };

  const sending = phase === "sending";
  const emailErrId = idFor("email-err");
  const zipsErrId = idFor("zips-err");
  const adultErrId = idFor("adult-err");

  return (
    <section className="alerts-signup" id={id} aria-labelledby={idFor("title")}>
      <div className="alerts-signup-head">
        <div>
          <h2 className="alerts-h2" id={idFor("title")} ref={titleRef} tabIndex={-1}>{S("title")}</h2>
          {phase !== "done" && <p className="alerts-hint">{S("intro")}</p>}
        </div>
        {onClose && (
          <button type="button" className="alerts-close" onClick={onClose} aria-label={S("close")}>
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <line x1="18" y1="6" x2="6" y2="18" />
              <line x1="6" y1="6" x2="18" y2="18" />
            </svg>
          </button>
        )}
      </div>

      {phase === "done" ? (
        <div className="alerts-success">
          <h3 className="alerts-success-title" ref={successRef} tabIndex={-1}>
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <circle cx="12" cy="12" r="10" />
              <polyline points="8 12.5 11 15.5 16.5 9" />
            </svg>
            {S("success_title")}
          </h3>
          <p className="alerts-text">{S("success_body")}</p>
          <button type="button" className="alerts-btn" onClick={startOver}>{S("success_again")}</button>
        </div>
      ) : (
        <form className="alerts-form" onSubmit={onSubmit} noValidate>
          <div className="alerts-field">
            <label className="alerts-label" htmlFor={idFor("email")}>{S("email_label")}</label>
            <input
              ref={emailRef}
              id={idFor("email")}
              className="alerts-input"
              type="email"
              name="email"
              autoComplete="email"
              inputMode="email"
              autoCapitalize="none"
              spellCheck={false}
              maxLength={254}
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              aria-invalid={errors?.email ? true : undefined}
              aria-describedby={errors?.email ? emailErrId : undefined}
            />
            {errors?.email && <p className="alerts-error" id={emailErrId}>{S("err_email")}</p>}
          </div>

          {/* Honeypot for bots: people never see or reach it, so it stays empty. */}
          <div className="alerts-hp" aria-hidden="true">
            <label htmlFor={idFor("website")}>{S("honeypot_label")}</label>
            <input
              id={idFor("website")}
              type="text"
              name="website"
              tabIndex={-1}
              autoComplete="off"
              value={website}
              onChange={(e) => setWebsite(e.target.value)}
            />
          </div>

          <fieldset className="alerts-fieldset">
            <legend className="alerts-legend">{S("zips_legend")}</legend>
            <div className="alerts-rows">
              {rows.map((row, i) => {
                const n = i + 1;
                const err = errors ? zipErrorText(errors.zips[i], row.zip) : null;
                const general = i === 0 && errors?.zipsGeneral ? S("err_zip_needed") : null;
                const errId = idFor(`zip-${row.id}-err`);
                return (
                  <div className={`alerts-zip-row${rows.length > 1 ? " can-remove" : ""}`} key={row.id}>
                    <div className="alerts-field">
                      <label className="alerts-label" htmlFor={idFor(`zip-${row.id}`)}>{S("zip_label", n)}</label>
                      <input
                        ref={(el) => {
                          if (el) zipRefs.current.set(row.id, el);
                          else zipRefs.current.delete(row.id);
                        }}
                        id={idFor(`zip-${row.id}`)}
                        className="alerts-input alerts-input-zip"
                        type="text"
                        inputMode="numeric"
                        autoComplete={i === 0 ? "postal-code" : "off"}
                        maxLength={10}
                        placeholder={A("lookup_placeholder")}
                        value={row.zip}
                        onChange={(e) => updateRow(row.id, { zip: e.target.value })}
                        aria-invalid={err || general ? true : undefined}
                        aria-describedby={err ? errId : general ? zipsErrId : undefined}
                      />
                    </div>
                    <div className="alerts-field">
                      <label className="alerts-label" htmlFor={idFor(`label-${row.id}`)}>
                        <span aria-hidden="true">{S("place_label_short")}</span>
                        <span className="alerts-sr-only">{S("place_label", n)}</span>
                      </label>
                      <select
                        id={idFor(`label-${row.id}`)}
                        className="alerts-select"
                        value={row.label}
                        onChange={(e) => updateRow(row.id, { label: e.target.value })}
                      >
                        <option value="">{S("place_none")}</option>
                        {ZIP_LABELS.map((value) => (
                          <option key={value} value={value}>{S(`labels.${value}`)}</option>
                        ))}
                      </select>
                    </div>
                    {rows.length > 1 && (
                      <button
                        type="button"
                        className="alerts-icon-btn"
                        onClick={() => removeRow(row.id)}
                        aria-label={S("remove_zip", n)}
                      >
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                          <line x1="18" y1="6" x2="6" y2="18" />
                          <line x1="6" y1="6" x2="18" y2="18" />
                        </svg>
                      </button>
                    )}
                    {err && <p className="alerts-error" id={errId}>{err}</p>}
                    {general && <p className="alerts-error" id={zipsErrId}>{general}</p>}
                  </div>
                );
              })}
            </div>
            {rows.length < MAX_SIGNUP_ZIPS && (
              <button type="button" className="alerts-add" ref={addRef} onClick={addRow}>
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" aria-hidden="true">
                  <line x1="12" y1="5" x2="12" y2="19" />
                  <line x1="5" y1="12" x2="19" y2="12" />
                </svg>
                {S("add_zip")}
              </button>
            )}
          </fieldset>

          <fieldset className="alerts-fieldset">
            <legend className="alerts-legend">{S("language_legend")}</legend>
            <div className="alerts-seg">
              {LANGUAGE_CHOICES.map((value) => (
                <label key={value}>
                  <input
                    type="radio"
                    name={idFor("language")}
                    value={value}
                    checked={language === value}
                    onChange={() => setLanguage(value)}
                  />
                  <span>{S(`language.${value}`)}</span>
                </label>
              ))}
            </div>
          </fieldset>

          <fieldset className="alerts-fieldset">
            <legend className="alerts-legend">{S("level_legend")}</legend>
            <div className="alerts-choices">
              {LEVEL_CHOICES.map((value) => (
                <label className="alerts-choice" key={value}>
                  <input
                    type="radio"
                    name={idFor("level")}
                    value={value}
                    checked={level === value}
                    onChange={() => setLevel(value)}
                  />
                  <span className="alerts-dot" style={{ background: LEVEL_DOT[value] }} aria-hidden="true" />
                  <span className="alerts-choice-title">{S(`level.${value}`)}</span>
                  <span className="alerts-choice-hint">{S(`level_hint.${value}`)}</span>
                </label>
              ))}
            </div>
          </fieldset>

          <div className="alerts-field">
            <label className="alerts-check">
              <input
                ref={adultRef}
                type="checkbox"
                name="is_adult"
                required
                checked={isAdult}
                onChange={(e) => setIsAdult(e.target.checked)}
                aria-invalid={errors?.isAdult ? true : undefined}
                aria-describedby={errors?.isAdult ? adultErrId : undefined}
              />
              <span>{S("adult_label")}</span>
            </label>
            {errors?.isAdult && <p className="alerts-error" id={adultErrId}>{S("err_adult")}</p>}
          </div>

          <p className="alerts-privacy">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <rect x="4" y="11" width="16" height="10" rx="2" />
              <path d="M8 11V7a4 4 0 0 1 8 0v4" />
            </svg>
            <span>{S("privacy")}</span>
          </p>

          <div className="alerts-submit-row">
            {serverError && <div className="alerts-form-error" role="alert">{S(`errors.${serverError}`)}</div>}
            <button type="submit" className="alerts-btn-primary" aria-disabled={sending ? true : undefined}>
              {sending && <span className="alerts-spinner alerts-spinner-dark" aria-hidden="true" />}
              {sending ? S("sending") : S("submit")}
            </button>
            <p className="alerts-hint" role="status" aria-live="polite">{sending && slow ? S("sending_slow") : ""}</p>
          </div>
        </form>
      )}
    </section>
  );
}
