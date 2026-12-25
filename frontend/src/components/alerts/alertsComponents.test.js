// Server-render smoke tests for the Alerts components. Vitest runs in Node
// with no DOM, so these render to HTML and check what a visitor gets: every
// field and label, the exact privacy note, the honeypot's attributes, and
// the replay drawn from the fixture. AlertsTab itself needs the app (and
// Leaflet) and is covered through these parts and alertsUtils.test.js.
import { describe, expect, it } from "vitest";
import { createElement as h } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { t } from "../../i18n.js";
import zipIndex from "../../data/alerts_zip_index.json";
import replaySample from "./__fixtures__/replay_sample.json";
import replayDstFall from "./__fixtures__/replay_dst_fall.json";
import AlertSignup from "./AlertSignup.jsx";
import AlertReplay, { ReplayPlayer } from "./AlertReplay.jsx";
import { normalizeReplay } from "./alertsUtils.js";

const EM_DASH = "\u2014";
// Text as React writes it into HTML.
const html = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#x27;");
const tagWith = (markup, attr) => markup.match(new RegExp(`<[^>]*${attr}[^>]*>`))?.[0] ?? "";

describe("AlertSignup (server render)", () => {
  it.each(["en", "es"])("%s: every field, the defaults and the exact privacy note", (lang) => {
    const out = renderToStaticMarkup(h(AlertSignup, { lang, zipIndex, initialZip: "75212", onClose: () => {} }));
    expect(out).toContain(html(t(lang, "alerts.signup.privacy")));
    expect(out).toContain(html(t(lang, "alerts.signup.title")));
    expect(tagWith(out, 'type="email"')).toContain('autoComplete="email"');
    expect(out).toContain('value="75212"'); // the ZIP being looked at fills the first row
    for (const value of ["Home", "School", "Work", "Other"]) {
      expect(out).toContain(`<option value="${value}">${html(t(lang, `alerts.signup.labels.${value}`))}</option>`);
    }
    // Language defaults to both, level to sensitive groups.
    expect(tagWith(out, 'value="both"')).toContain("checked");
    expect(tagWith(out, 'value="en"')).not.toContain("checked");
    expect(tagWith(out, 'value="sensitive"')).toContain("checked");
    expect(tagWith(out, 'value="everyone"')).not.toContain("checked");
    // The 18+ box starts unchecked and is required.
    const adult = tagWith(out, 'type="checkbox"');
    expect(adult).toContain("required");
    expect(adult).not.toContain("checked");
    expect(out).toContain(html(t(lang, "alerts.signup.adult_label")));
    expect(out).not.toContain(EM_DASH);
  });

  it("hides the honeypot from people, keyboards and screen readers", () => {
    const out = renderToStaticMarkup(h(AlertSignup, { lang: "en", zipIndex }));
    const field = tagWith(out, 'name="website"');
    expect(field).toContain('tabindex="-1"');
    expect(field).toContain('autoComplete="off"');
    expect(field).toContain('value=""');
    expect(out).toMatch(/<div class="alerts-hp" aria-hidden="true">/);
  });

  it("labels the ZIP rows and starts with one empty row", () => {
    const out = renderToStaticMarkup(h(AlertSignup, { lang: "es", zipIndex }));
    expect(out).toContain(html(t("es", "alerts.signup.zip_label", 1)));
    expect(out).toContain(html(t("es", "alerts.signup.place_label", 1)));
    expect(out).toContain(html(t("es", "alerts.signup.add_zip")));
    expect(out.match(/alerts-zip-row/g)).toHaveLength(1);
  });
});

describe("ReplayPlayer (server render)", () => {
  const replay = normalizeReplay(replaySample);

  it.each(["en", "es"])("%s: draws the fixture with its markers, controls and table", (lang) => {
    const out = renderToStaticMarkup(h(ReplayPlayer, { replay, lang }));
    expect(out).toContain('role="img"');
    expect(out).toContain(html(t(lang, "alerts.replay.threshold_line", 31)));
    expect(out).toContain(html(t(lang, "alerts.replay.orange_line")));
    expect(out).toContain(html(t(lang, "alerts.replay.alert_sent")));
    expect(out).toContain(html(t(lang, "alerts.replay.onset")));
    expect(out).toContain(html(t(lang, "alerts.replay.lead", 2)));
    expect(out).toContain(html(replaySample[lang === "es" ? "title_es" : "title"]));
    const slider = tagWith(out, 'type="range"');
    expect(slider).toContain('max="18"');
    expect(slider).toContain(`aria-label="${html(t(lang, "alerts.replay.slider_label"))}"`);
    expect(out.match(/<tr/g)).toHaveLength(20); // header + 19 hours
    expect(out).not.toContain(EM_DASH);
    expect(out).not.toMatch(/NaN|undefined|Infinity/);
  });

  it("states the current hour in words", () => {
    const at = (initialFrame) => renderToStaticMarkup(h(ReplayPlayer, { replay, lang: "en", initialFrame }));
    // 2 h before onset, when the forecast alert went out: the 7 PM hour's
    // reading was complete at 8 PM, the earliest the hourly job could send it.
    const alertHour = at(10);
    expect(alertHour).toContain("Jul 4, 8 PM · 2 h before the air turned orange");
    expect(alertHour).not.toContain("Jul 4, 7 PM · ");
    expect(alertHour).toContain("NowCast 21.7 µg/m³");
    expect(alertHour).toContain("Chance of orange in the next 3 hours: 44%");
    expect(alertHour).toContain("Alert sent: the forecast passed the alert threshold");
    const onset = at(12);
    expect(onset).toContain("Unhealthy for Sensitive Groups · AQI 115");
    expect(onset).toContain("Alert already sent");
    expect(onset).toContain("--dot:#FF7E00"); // the sensor dot turns orange
    const gap = at(4); // the hour with no reading
    expect(gap).toContain("No reading this hour");
    expect(gap).toContain("no forecast this hour");
    expect(at(0)).toContain("No alert yet");
  });

  it("gives the lead time of the credited alert when an earlier alert is in view", () => {
    const hours = replaySample.hours.map((hr) => ({
      ...hr,
      alert: hr.offset_h === -9 || hr.offset_h === -3,
      reason: hr.offset_h === -9 ? "forecast" : hr.offset_h === -3 ? "sensor_first_here" : null,
    }));
    const two = normalizeReplay({ ...replaySample, hours, first_alert_offset_h: -3, first_alert_reason: "sensor_first_here" });
    const at = (initialFrame) => renderToStaticMarkup(h(ReplayPlayer, { replay: two, lang: "en", initialFrame }));
    const start = at(0);
    expect(start).toContain(html(t("en", "alerts.replay.lead", 3)));
    expect(start).not.toContain(html(t("en", "alerts.replay.lead", 9)));
    expect(start).toContain("The alert went out 3 h before.");
    expect(at(3)).toContain("Alert sent: the forecast passed the alert threshold"); // the -9 alert, in words
    expect(at(4)).toContain("Alert already sent");
    expect(at(9)).toContain("Alert sent: this sensor reached orange");
  });

  it("offers Play, and Play again at the end", () => {
    expect(renderToStaticMarkup(h(ReplayPlayer, { replay, lang: "en" }))).toContain('aria-label="Play"');
    expect(renderToStaticMarkup(h(ReplayPlayer, { replay, lang: "es", initialFrame: 18 })))
      .toContain(`aria-label="${html(t("es", "alerts.replay.play_again"))}"`);
  });

  // A row's time_local is the start of its hour, but its reading exists only
  // once the hour is over, so every time on screen is the end of the hour:
  // the same convention as the live tab's "Since" and the emails. Leads and
  // the chart's axis (hours from onset) do not change.
  const tableTimes = (out) => [...out.matchAll(/<tr[^>]*><td>([^<]*)<\/td>/g)].map((m) => m[1]);
  const sliderText = (out) => tagWith(out, 'type="range"').match(/aria-valuetext="([^"]*)"/)?.[1];

  it("shows every hour at its end: readout, slider, events and table", () => {
    const out = renderToStaticMarkup(h(ReplayPlayer, { replay, lang: "en", initialFrame: 10 }));
    expect(out).toContain("Jul 4, 8 PM · 2 h before the air turned orange");
    expect(sliderText(out)).toBe("Jul 4, 8 PM, 2 h before the air turned orange");
    expect(out).toContain("<strong>Alert sent</strong> · Jul 4, 8 PM: the forecast passed the alert threshold");
    expect(out).toContain("<strong>Air turned orange</strong> · Jul 4, 10 PM");
    expect(out).toContain(html(t("en", "alerts.replay.lead", 2)));
    const times = tableTimes(out);
    expect(times).toHaveLength(19);
    expect(times[0]).toBe("Jul 4, 10 AM"); // the 9 AM hour
    expect(times[10]).toBe("Jul 4, 8 PM"); // the alert hour (7 PM to 8 PM)
    expect(times[12]).toBe("Jul 4, 10 PM"); // onset (9 PM to 10 PM)
    expect(times[14]).toBe("Jul 5, 12 AM"); // the 11 PM hour ends at midnight
    expect(times[18]).toBe("Jul 5, 4 AM"); // the last hour, with no row after it
    expect(out).toContain(html(t("en", "alerts.replay.times_note")));
    // The axis still counts hours from onset.
    for (const tick of ["-12 h", "-3 h", ">0<", "+6 h"]) expect(out).toContain(tick);
  });

  it("does the same in Spanish", () => {
    const out = renderToStaticMarkup(h(ReplayPlayer, { replay, lang: "es", initialFrame: 10 }));
    expect(out).toContain("4 jul, 8 p. m. · 2 h antes de que el aire llegara a naranja");
    expect(sliderText(out)).toBe("4 jul, 8 p. m., 2 h antes de que el aire llegara a naranja");
    expect(out).toContain("<strong>Alerta enviada</strong> · 4 jul, 8 p. m.: el pronóstico pasó el umbral de alerta");
    expect(out).toContain("<strong>El aire llegó a naranja</strong> · 4 jul, 10 p. m.");
    expect(tableTimes(out)[14]).toBe("5 jul, 12 a. m.");
    expect(out).toContain(html(t("es", "alerts.replay.times_note")));
  });

  it("keeps a DST change straight: 1 AM comes twice when daylight saving time ends", () => {
    const dst = normalizeReplay(replayDstFall);
    const out = renderToStaticMarkup(h(ReplayPlayer, { replay: dst, lang: "en", initialFrame: 11 }));
    expect(out).toContain("<strong>Alert sent</strong> · Nov 1, 1 AM: a sensor within a mile reached orange");
    expect(out).toContain("<strong>Air turned orange</strong> · Nov 1, 2 AM");
    expect(out).toContain(html(t("en", "alerts.replay.lead", 1)));
    expect(sliderText(out)).toBe("Nov 1, 1 AM, 1 h before the air turned orange");
    const times = tableTimes(out);
    // 11 PM CDT ends at 12 AM; 12 AM CDT at 1 AM CDT; 1 AM CDT at 1 AM CST; 1 AM CST at 2 AM.
    expect(times.slice(9, 14)).toEqual(["Nov 1, 12 AM", "Nov 1, 1 AM", "Nov 1, 1 AM", "Nov 1, 2 AM", "Nov 1, 3 AM"]);
    expect(times[18]).toBe("Nov 1, 8 AM");
    expect(out).not.toMatch(/NaN|undefined|Infinity/);
  });

  it("says AQI in English and ICA in Spanish", () => {
    const en = renderToStaticMarkup(h(ReplayPlayer, { replay, lang: "en", initialFrame: 12 }));
    const es = renderToStaticMarkup(h(ReplayPlayer, { replay, lang: "es", initialFrame: 12 }));
    expect(en).toContain("Unhealthy for Sensitive Groups · AQI 115");
    expect(en).toContain('<th scope="col">AQI category</th>');
    expect(es).toContain("Insalubre para grupos sensibles · ICA 115");
    expect(es).toContain('<th scope="col">Categoría del ICA</th>');
    expect(es).not.toMatch(/\bAQI\b/);
  });
});

describe("AlertReplay (server render)", () => {
  it("refuses a malformed event id without fetching it", () => {
    const out = renderToStaticMarkup(h(AlertReplay, { eventId: "../../etc/passwd", lang: "en" }));
    expect(out).toContain(html(t("en", "alerts.replay.not_found")));
  });

  it("starts out loading a valid id, with a way back", () => {
    const out = renderToStaticMarkup(h(AlertReplay, { eventId: "s123456_20260704T2100", lang: "es" }));
    expect(out).toContain(html(t("es", "alerts.replay.loading")));
    expect(out).toContain(html(t("es", "alerts.replay.back")));
    expect(out).toContain('href="?tab=alerts"');
  });
});
