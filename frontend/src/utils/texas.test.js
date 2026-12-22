import { describe, expect, it } from "vitest";
import outline from "../data/texas_outline.json";
import { inTexas, isTexasMonitor } from "./texas.js";

// [name, lat, lon]: places near the state line and the coast, where a coarse
// outline would go wrong.
const IN_TEXAS = [
  ["Dallas", 32.7767, -96.797],
  ["Houston", 29.7604, -95.3698],
  ["Austin", 30.2672, -97.7431],
  ["Galveston seawall", 29.286, -94.801],
  ["South Padre Island", 26.1118, -97.1681],
  ["Port Aransas", 27.8339, -97.0611],
  ["Corpus Christi bayfront", 27.7954, -97.392],
  ["El Paso downtown", 31.7587, -106.4869],
  ["Brownsville", 25.9017, -97.4975],
  ["Laredo", 27.5306, -99.4803],
  ["Texarkana, Texas", 33.4251, -94.0477],
  ["Beaumont", 30.0802, -94.1266],
  ["Amarillo", 35.222, -101.8313],
];

const OUTSIDE_TEXAS = [
  ["Ciudad Juarez", 31.72, -106.46],
  ["Sunland Park, New Mexico", 31.796, -106.58],
  ["Hobbs, New Mexico", 32.7267, -103.1233],
  ["Santa Fe", 35.687, -105.9378],
  ["Oklahoma City", 35.4676, -97.5164],
  ["Healdton, Oklahoma", 34.2569, -97.4742],
  ["Texarkana, Arkansas", 33.4418, -94.0377],
  ["Shreveport", 32.5252, -93.7502],
  ["Vinton, Louisiana", 30.2278, -93.5797],
  ["Matamoros", 25.869, -97.5027],
  ["Nuevo Laredo", 27.4763, -99.5164],
  ["Reynosa", 26.0508, -98.2979],
  ["Gulf of Mexico, offshore", 28.5, -95.0],
];

describe("inTexas", () => {
  it.each(IN_TEXAS)("%s is in Texas", (_name, lat, lon) => {
    expect(inTexas(lat, lon)).toBe(true);
  });

  it.each(OUTSIDE_TEXAS)("%s is outside Texas", (_name, lat, lon) => {
    expect(inTexas(lat, lon)).toBe(false);
  });

  it("is false for missing or non-numeric coordinates", () => {
    for (const [lat, lon] of [[null, -97], [32, undefined], [NaN, -97], ["32.7", "-96.8"], [Infinity, -97]]) {
      expect(inTexas(lat, lon)).toBe(false);
    }
  });

  it("uses an outline of lon, lat pairs that spans Texas", () => {
    const ring = outline.ring;
    expect(ring.length % 2).toBe(0);
    expect(ring.length / 2).toBeGreaterThan(1000);
    const lons = ring.filter((_, i) => i % 2 === 0);
    const lats = ring.filter((_, i) => i % 2 === 1);
    expect(Math.min(...lons)).toBeCloseTo(-106.65, 1);
    expect(Math.max(...lons)).toBeCloseTo(-93.51, 1);
    expect(Math.min(...lats)).toBeCloseTo(25.84, 1);
    expect(Math.max(...lats)).toBeCloseTo(36.5, 1);
  });
});

describe("isTexasMonitor", () => {
  it("goes by the AQS site id's state code when there is one", () => {
    expect(isTexasMonitor({ id: "484530014", lat: 30.35, lon: -97.76 })).toBe(true);
    // A Texas id wins even where the outline says otherwise (a site on the Rio
    // Grande's bank, say, which the simplified outline can leave out).
    expect(inTexas(27.4763, -99.5164)).toBe(false);
    expect(isTexasMonitor({ id: "484790016", lat: 27.4763, lon: -99.5164 })).toBe(true);
    expect(isTexasMonitor({ id: "220190009", lat: 30.2278, lon: -93.5797 })).toBe(false);   // Vinton, Louisiana
    expect(isTexasMonitor({ id: "350130021", lat: 31.7961, lon: -106.5839 })).toBe(false);  // New Mexico
    expect(isTexasMonitor({ id: 400190296, lat: 34.2569, lon: -97.4742 })).toBe(false);     // numeric id, Oklahoma
    // 12-digit FullAQSIDs (840 = United States, then the state code).
    expect(isTexasMonitor({ id: "840482091629", lat: 30.4449, lon: -97.5769 })).toBe(true);
    expect(isTexasMonitor({ id: "840220190009", lat: 30.2278, lon: -93.5797 })).toBe(false);
  });

  it("falls back to the outline without a 9-digit id", () => {
    expect(isTexasMonitor({ id: "MX0001", lat: 32.7767, lon: -96.797 })).toBe(true);
    expect(isTexasMonitor({ lat: 25.869, lon: -97.5027 })).toBe(false);
    expect(isTexasMonitor(null)).toBe(false);
  });
});
