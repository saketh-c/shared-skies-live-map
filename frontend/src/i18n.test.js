import { describe, expect, it } from "vitest";
import { getAQIInfo } from "./utils/aqi.js";
import { formatPercentile, linkedLang, t, translateHealth } from "./i18n.js";

const CATEGORY_PM25 = { Good: 5, Moderate: 11, Elevated: 14, High: 30 };

describe("health messages", () => {
  it("English matches getAQIInfo for every category", () => {
    for (const [cat, pm25] of Object.entries(CATEGORY_PM25)) {
      expect(translateHealth("en", cat)).toBe(getAQIInfo(pm25).health_msg);
    }
  });

  it("Spanish has its own text for every category, without em dashes", () => {
    for (const cat of Object.keys(CATEGORY_PM25)) {
      const es = translateHealth("es", cat);
      expect(es).not.toBe(translateHealth("en", cat));
      expect(es).not.toContain("\u2014");
    }
  });
});

describe("the language a link asks for", () => {
  it("is read from lang, and only when the site speaks it", () => {
    expect(linkedLang("?tab=alerts&zip=75212&lang=es")).toBe("es");
    expect(linkedLang("?lang=en")).toBe("en");
    for (const search of ["", undefined, "?tab=alerts", "?lang=", "?lang=fr", "?lang=ES", "?lang=constructor"]) {
      expect(linkedLang(search)).toBeNull();
    }
  });
});

describe("calibration and live-layer strings", () => {
  it.each(["en", "es"])("%s strings render and avoid em dashes", (lang) => {
    const strings = [
      t(lang, "calib_applied", 46),
      t(lang, "calib_accuracy", "1.6"),
      t(lang, "calib_unavailable"),
      t(lang, "calib_reused", "Nov 2, 3:15 PM"),
      t(lang, "before_calibration", "8.70"),
      t(lang, "weather_source", "KAUS", "2:53 PM"),
      t(lang, "map_showing_saved", "2:53 PM"),
      t(lang, "map_waking_server"),
      t(lang, "updated_hours_ago", 3),
      t(lang, "sensor_tip_value", "5.9", "8.4"),
      t(lang, "monitor_tip_title", "Austin Webberville"),
      t(lang, "monitor_tip_value", "5.9", 22),
      t(lang, "monitor_tip_map", "6.1"),
      t(lang, "guide.about_body"),
      t(lang, "guide.about_calib"),
    ];
    for (const s of strings) {
      expect(typeof s).toBe("string");
      expect(s).not.toContain("\u2014");
      expect(s).not.toMatch(/undefined|null/);
    }
    expect(t(lang, "calib_applied", 46)).toContain("46");
    expect(t(lang, "calib_accuracy", "1.6")).toContain("±1.6");
  });

  it("omits the raw value and hours when they are missing", () => {
    expect(t("en", "sensor_tip_value", "5.9", null)).toBe("24-hr avg 5.9 µg/m³");
    expect(t("en", "sensor_tip_value", "5.9", "8.4")).toBe("24-hr avg 5.9 µg/m³ (raw 8.4)");
    expect(t("en", "monitor_tip_value", "5.9", null)).toBe("24-hr avg 5.9 µg/m³");
    expect(t("en", "weather_source", "KAUS", null)).toBe("NWS · KAUS");
    expect(t("en", "calib_reused", null)).toBe(
      "Using the last EPA calibration; current monitor data unavailable");
  });

  it("credits EPA AirNow and the National Weather Service in both languages", () => {
    for (const lang of ["en", "es"]) {
      const text = JSON.stringify(t(lang, "credits"));
      expect(text).toContain("https://www.airnow.gov/");
      expect(text).toContain("https://www.weather.gov/");
      expect(text).not.toContain("\u2014");
    }
  });

  it("uses N/A, not a dash, for a missing percentile", () => {
    expect(formatPercentile("en", null)).toBe("N/A");
  });
});

describe("Texas-only map dots: legend note and Sensors tab counts", () => {
  it.each(["en", "es"])("%s strings render and avoid em dashes", (lang) => {
    const strings = [
      t(lang, "monitors_few_note", 0),
      t(lang, "monitors_few_note", 1),
      t(lang, "monitors_few_note", 5),
      t(lang, "quantum.existing_sensors", "310"),
      t(lang, "quantum.existing_outside", "115", "10"),
      t(lang, "quantum.tab_intro_body", { k: 25, n: "6,896", existing: "425" }),
      t(lang, "quantum.tab_intro_body", { k: 25, n: "6,896", existing: null }),
    ];
    for (const s of strings) {
      expect(typeof s).toBe("string");
      expect(s).not.toContain("\u2014");
      expect(s).not.toMatch(/undefined|null|NaN/);
    }
  });

  it("counts monitors in English with the right number words", () => {
    expect(t("en", "monitors_few_note", 0)).toMatch(/^No EPA monitor in Texas has a current 24-hour average: /);
    expect(t("en", "monitors_few_note", 1)).toMatch(/^Only 1 EPA monitor in Texas has a current 24-hour average: /);
    expect(t("en", "monitors_few_note", 5)).toMatch(/^Only 5 EPA monitors in Texas have a current 24-hour average: /);
    expect(t("en", "monitors_few_note", 5)).toContain("(TCEQ)");
    expect(t("en", "monitors_few_note", 5)).toContain("Dots outside Texas are not shown.");
  });

  it("counts monitors in Spanish with the right verb forms", () => {
    expect(t("es", "monitors_few_note", 0)).toMatch(/^Ningún monitor de la EPA en Texas tiene un promedio actual de 24 horas: /);
    expect(t("es", "monitors_few_note", 1)).toMatch(/^Solo 1 monitor de la EPA en Texas tiene un promedio actual de 24 horas: /);
    expect(t("es", "monitors_few_note", 5)).toMatch(/^Solo 5 monitores de la EPA en Texas tienen un promedio actual de 24 horas: /);
    expect(t("es", "monitors_few_note", 5)).toContain("monitores estatales de Texas (TCEQ)");
  });

  it("names Texas in the Sensors tab count and gives the coverage radius", () => {
    expect(t("en", "quantum.existing_sensors", "310")).toBe("310 existing PurpleAir sensors in Texas");
    expect(t("es", "quantum.existing_sensors", "310")).toBe("310 sensores PurpleAir existentes en Texas");
    expect(t("en", "quantum.existing_outside", "115", "10")).toBe(
      "Plus 115 outside Texas, not drawn: the live PurpleAir list covers a box around the state that reaches into "
      + "neighboring states and Mexico. Only sensors within 10 miles of a Texas tract count toward its coverage.");
    expect(t("en", "quantum.existing_outside", "115", "10")).not.toMatch(/just across/);
    expect(t("es", "quantum.existing_outside", "115", "10")).toContain("hay 115 fuera de Texas que no se muestran");
    expect(t("es", "quantum.existing_outside", "1", "10")).toContain("hay 1 fuera de Texas que no se muestra:");
    expect(t("es", "quantum.existing_outside", "115", "10")).toContain("a menos de 10 millas");
  });
});
