// What the map's tooltips say, in both languages: the text on both maps comes
// from tips.js, so a wrong word or a stray "undefined" would show on every dot.
import { describe, expect, it } from "vitest";
import {
  alertBounds,
  alertPlace,
  alertSensorTip,
  isNum,
  monitorTip,
  normGeoid,
  sensorTip,
  tractTip,
} from "./tips.js";

/** Everything a tooltip puts on the page. */
const words = (tip) => [tip.title ?? tip.name, ...(tip.lines ?? [tip.county])].join(" | ");

describe("isNum", () => {
  it("is true only for real numbers", () => {
    for (const v of [0, -3.2, 12]) expect(isNum(v)).toBe(true);
    for (const v of [null, undefined, NaN, Infinity, "8.4", true]) expect(isNum(v)).toBe(false);
  });
});

describe("normGeoid", () => {
  it("gives an 11-digit text GEOID", () => {
    expect(normGeoid("48113019102")).toBe("48113019102");
    expect(normGeoid(48113019102)).toBe("48113019102");
    expect(normGeoid(1001020100)).toBe("01001020100"); // Alabama: a number drops the zero
  });

  it("is empty for a missing GEOID", () => {
    for (const v of [null, undefined, "", 0]) expect(normGeoid(v)).toBe("");
  });
});

describe("tractTip (a tract's hover card)", () => {
  const PRED = { geoid: "48113019102", pm25: 8.37, epa_aqi: 46, color: "#1fc293", category: "Good", county: "Dallas County" };

  it("has the tract's name, reading, color and county", () => {
    expect(tractTip(PRED, "Census Tract 191.02", "48113019102", "en")).toEqual({
      name: "Census Tract 191.02", pm25: 8.37, epaAqi: 46, color: "#1fc293", category: "Good", county: "Dallas",
    });
  });

  it("does not repeat the English name in Spanish", () => {
    const tip = tractTip(PRED, "Census Tract 191.02", "48113019102", "es");
    expect(tip.name).toBe("Tracto censal 191.02");
    // The card translates the category itself, so it stays the feed's word here.
    expect(tip.category).toBe("Good");
  });

  it("is null without a prediction, so no card opens", () => {
    expect(tractTip(undefined, "Census Tract 191.02", "48113019102", "en")).toBeNull();
    expect(tractTip(null, "Census Tract 191.02", "48113019102", "es")).toBeNull();
  });

  it("falls back to the GEOID for a tract without a name", () => {
    expect(tractTip(PRED, undefined, "48113019102", "en").name).toBe("Census Tract 48113019102");
    expect(tractTip(PRED, null, "48113019102", "es").name).toBe("Tracto censal 48113019102");
  });

  it("works out the AQI when the prediction has none, and keeps an AQI of 0", () => {
    const { epa_aqi: _, ...noAqi } = PRED;
    expect(tractTip(noAqi, "Census Tract 1", "48113019102", "en").epaAqi).toBe(46); // 8.37 -> 8.3 -> AQI 46
    expect(tractTip({ ...noAqi, pm25: 9.1 }, "Census Tract 1", "48113019102", "en").epaAqi).toBe(51);
    expect(tractTip({ ...PRED, pm25: 0, epa_aqi: 0 }, "Census Tract 1", "48113019102", "en")).toMatchObject({ pm25: 0, epaAqi: 0 });
  });

  it("leaves the county out when it is missing, and only takes the word County off the end", () => {
    expect(tractTip({ ...PRED, county: null }, "Census Tract 1", "48113019102", "en").county).toBe("");
    expect(tractTip({ ...PRED, county: undefined }, "Census Tract 1", "48113019102", "en").county).toBe("");
    expect(tractTip({ ...PRED, county: "Deaf Smith" }, "Census Tract 1", "48113019102", "en").county).toBe("Deaf Smith");
  });
});

describe("sensorTip (a live PurpleAir dot)", () => {
  const SENSOR = { lat: 32.8, lon: -96.8, pm25: 5.94, pm25_raw: 8.41 };

  it("shows the raw reading beside a calibrated one", () => {
    expect(sensorTip(SENSOR, true, "en")).toEqual({
      title: "PurpleAir sensor", lines: ["24-hr avg 5.9 µg/m³ (raw 8.4)"],
    });
    expect(sensorTip(SENSOR, true, "es")).toEqual({
      title: "Sensor PurpleAir", lines: ["Media 24 h 5.9 µg/m³ (sin corregir 8.4)"],
    });
  });

  it("shows one reading while there is no calibration", () => {
    expect(sensorTip(SENSOR, false, "en").lines).toEqual(["24-hr avg 5.9 µg/m³"]);
    expect(sensorTip(SENSOR, false, "es").lines).toEqual(["Media 24 h 5.9 µg/m³"]);
  });

  it("leaves the raw reading out when calibration hardly moved it, or when it is missing", () => {
    expect(sensorTip({ ...SENSOR, pm25: 8.4, pm25_raw: 8.42 }, true, "en").lines).toEqual(["24-hr avg 8.4 µg/m³"]);
    for (const pm25_raw of [null, undefined, NaN, "8.4"]) {
      expect(sensorTip({ ...SENSOR, pm25_raw }, true, "en").lines).toEqual(["24-hr avg 5.9 µg/m³"]);
    }
  });

  it("counts a raw reading below the calibrated one too, and a reading of 0", () => {
    expect(sensorTip({ ...SENSOR, pm25: 6.2, pm25_raw: 5.1 }, true, "en").lines).toEqual(["24-hr avg 6.2 µg/m³ (raw 5.1)"]);
    expect(sensorTip({ ...SENSOR, pm25: 0, pm25_raw: 0 }, true, "en").lines).toEqual(["24-hr avg 0.0 µg/m³"]);
  });
});

describe("monitorTip (an EPA AirNow monitor)", () => {
  const MONITOR = { id: "484530014", name: "Austin Webberville Rd", lat: 30.26, lon: -97.71, pm25: 7, hours: 22, map_pm25: 6.449 };

  it("names the monitor and gives its average, its hours of data and the map's value there", () => {
    expect(monitorTip(MONITOR, "en")).toEqual({
      title: "EPA monitor · Austin Webberville Rd",
      lines: ["24-hr avg 7.0 µg/m³ (22 h of data)", "Map here: 6.4 µg/m³"],
    });
    expect(monitorTip(MONITOR, "es")).toEqual({
      title: "Monitor de la EPA · Austin Webberville Rd",
      lines: ["Media 24 h 7.0 µg/m³ (22 h de datos)", "Mapa aquí: 6.4 µg/m³"],
    });
  });

  it("leaves out the hours and the map's value when they are missing", () => {
    for (const lang of ["en", "es"]) {
      const tip = monitorTip({ ...MONITOR, hours: null, map_pm25: undefined }, lang);
      expect(tip.lines).toHaveLength(1);
      expect(tip.lines[0]).toMatch(/7\.0 µg\/m³$/);
    }
  });

  it("goes by the id when there is no name, and never shows a missing one", () => {
    expect(monitorTip({ ...MONITOR, name: "" }, "en").title).toBe("EPA monitor · 484530014");
    expect(words(monitorTip({ lat: 30, lon: -97, pm25: 7 }, "en"))).not.toMatch(/undefined|null|NaN/);
    expect(words(monitorTip({ lat: 30, lon: -97, pm25: 7 }, "es"))).not.toMatch(/undefined|null|NaN/);
  });

  it("keeps markup in a monitor's name as plain text", () => {
    expect(monitorTip({ ...MONITOR, name: "<b>A & B</b>" }, "en").title).toBe("EPA monitor · <b>A & B</b>");
  });
});

describe("alert highlight (\"Show sensors on map\")", () => {
  const NEAREST = {
    zip: "75212", place: { en: "West Dallas (75212)", es: "West Dallas (75212)" },
    sensors: [{ id: 280474, lat: 32.777, lon: -96.89 }], bbox: [32.75, -96.92, 32.8, -96.85],
    usesNearest: true, nearestMilesText: "5",
  };

  it("names the place in the page's language, else in English, else by the ZIP code", () => {
    const named = { zip: "75044", place: { en: "ZIP 75044", es: "el código postal 75044" } };
    expect(alertPlace(named, "en")).toBe("ZIP 75044");
    expect(alertPlace(named, "es")).toBe("el código postal 75044");
    expect(alertPlace({ zip: "75044", place: { en: "ZIP 75044" } }, "es")).toBe("ZIP 75044");
    expect(alertPlace({ zip: "75044" }, "es")).toBe("75044");
  });

  it("says how far the closest sensor is when the ZIP code has none of its own", () => {
    expect(alertSensorTip(NEAREST.sensors[0], NEAREST, "en")).toEqual({
      title: "PurpleAir sensor 280474", lines: ["Closest sensor to West Dallas (75212), about 5 miles away"],
    });
    expect(alertSensorTip(NEAREST.sensors[0], NEAREST, "es")).toEqual({
      title: "Sensor PurpleAir 280474", lines: ["Sensor más cercano a West Dallas (75212), a unas 5 millas"],
    });
  });

  it("otherwise says which place the sensor is used for, also when the distance is missing", () => {
    for (const highlight of [{ ...NEAREST, usesNearest: false }, { ...NEAREST, nearestMilesText: null }]) {
      expect(alertSensorTip(highlight.sensors[0], highlight, "en").lines).toEqual(["Used for West Dallas (75212)"]);
      expect(alertSensorTip(highlight.sensors[0], highlight, "es").lines).toEqual(["Usado para West Dallas (75212)"]);
    }
  });
});

describe("alertBounds (what the map flies to)", () => {
  const sensors = [{ id: 1, lat: 32.9, lon: -96.6 }, { id: 2, lat: 32.7, lon: -96.9 }];

  it("holds every sensor and the ZIP code's box [latMin, lonMin, latMax, lonMax]", () => {
    expect(alertBounds({ sensors, bbox: [32.75, -97.1, 33.0, -96.8] })).toEqual({
      south: 32.7, west: -97.1, north: 33.0, east: -96.6,
    });
  });

  it("goes by the sensors alone without a usable box, and by the box alone without sensors", () => {
    const bySensors = { south: 32.7, west: -96.9, north: 32.9, east: -96.6 };
    for (const bbox of [undefined, null, [], [32.7, -97, 33], [32.7, -97, 33, null], "32,-97,33,-96"]) {
      expect(alertBounds({ sensors, bbox })).toEqual(bySensors);
    }
    const byBox = { south: 32.75, west: -96.92, north: 32.8, east: -96.85 };
    expect(alertBounds({ sensors: [], bbox: [32.75, -96.92, 32.8, -96.85] })).toEqual(byBox);
    expect(alertBounds({ bbox: [32.75, -96.92, 32.8, -96.85] })).toEqual(byBox);
  });

  it("skips sensors without a position", () => {
    expect(alertBounds({ sensors: [{ id: 3 }, null, { id: 4, lat: null, lon: -96 }, { id: 5, lat: "32", lon: -96 }, sensors[0]] }))
      .toEqual({ south: 32.9, west: -96.6, north: 32.9, east: -96.6 });
  });

  it("is null when there is nothing to show", () => {
    for (const highlight of [null, undefined, {}, { sensors: [], bbox: null }, { sensors: [{ id: 3 }] }]) {
      expect(alertBounds(highlight)).toBeNull();
    }
  });
});

describe("all tooltips", () => {
  it("never use an em dash", () => {
    for (const lang of ["en", "es"]) {
      const highlight = { zip: "75044", sensors: [], place: { en: "ZIP 75044", es: "el código postal 75044" } };
      const tips = [
        tractTip({ pm25: 8.4, category: "Good", color: "#1fc293", county: "Dallas County" }, "Census Tract 1", "48113000100", lang),
        sensorTip({ pm25: 5.9, pm25_raw: 8.4 }, true, lang),
        monitorTip({ id: "1", pm25: 7, hours: 22, map_pm25: 6 }, lang),
        alertSensorTip({ id: 1 }, highlight, lang),
        alertSensorTip({ id: 1 }, { ...highlight, usesNearest: true, nearestMilesText: "5" }, lang),
      ];
      for (const tip of tips) {
        expect(words(tip)).not.toContain("\u2014");
        expect(words(tip)).not.toMatch(/undefined|null|NaN/);
      }
    }
  });
});
