import { describe, expect, it } from "vitest";
import packedArea from "../../data/alerts_area.json";
import zipIndex from "../../data/alerts_zip_index.json";
import { pm25Color } from "../../utils/aqi.js";
import {
  alertSensorPoints, areaSources, existingPoints, readingPoints, recommendedPoints, unpackArea, zipAtPlace, zipBounds,
} from "./mapData.js";

const area = unpackArea(packedArea);

describe("dots", () => {
  it("live readings keep their order, color and place in the list", () => {
    const { features } = readingPoints([{ lat: 30, lon: -97, pm25: 4 }, { lat: 31, lon: -98, pm25: 20 }]);
    expect(features.map((f) => f.properties)).toEqual([{ i: 0, color: pm25Color(4) }, { i: 1, color: pm25Color(20) }]);
    expect(features[1].geometry.coordinates).toEqual([-98, 31]);
  });
  it("nothing loaded yet means no dots, not an error", () => {
    for (const make of [readingPoints, existingPoints, recommendedPoints, alertSensorPoints]) {
      expect(make(null).features).toEqual([]);
    }
  });
  it("existing sensors outside Texas are left out", () => {
    const { features } = existingPoints([{ lat: 32.78, lon: -96.8 }, { lat: 35.47, lon: -97.52 }, { lat: null, lon: null }]);
    expect(features.map((f) => f.geometry.coordinates)).toEqual([[-96.8, 32.78]]);
  });
  it("the best-ranked recommended sensors are drawn last, on top", () => {
    const list = [{ lat: 30, lon: -97, placement_rank: 1 }, { lat: 31, lon: -98, placement_rank: 12 }, { lat: 32, lon: -99 }];
    const { features } = recommendedPoints(list);
    expect(features.map((f) => f.properties)).toEqual([
      { i: 2, rank: "", top: false }, { i: 1, rank: 12, top: false }, { i: 0, rank: 1, top: true },
    ]);
  });
});

describe("the alerts area", () => {
  const sources = areaSources(area);
  it("is unpacked into closed rings", () => {
    // Two squares side by side: their common side is written once, and the second one reads it backwards.
    const square = unpackArea({
      bounds: [0, 0, 2, 1], outline: [[0, 2]], holes: [],
      lines: [[1e5, 1e5, -1e5, 0, 0, -1e5, 1e5, 0], [1e5, 0, 0, 1e5], [1e5, 0, 1e5, 0, 0, 1e5, -1e5, 0]],
      zips: [{ zip: "a", label: [0.5, 0.5], shape: [[[0, 1]]] }, { zip: "b", label: [1.5, 0.5], shape: [[[2, ~1]]] }],
    });
    expect(square.zips[0].geometry).toEqual({ type: "Polygon", coordinates: [[[1, 1], [0, 1], [0, 0], [1, 0], [1, 1]]] });
    expect(square.zips[1].geometry).toEqual({ type: "Polygon", coordinates: [[[1, 0], [2, 0], [2, 1], [1, 1], [1, 0]]] });
    expect(square.outline).toEqual([[[1, 1], [0, 1], [0, 0], [1, 0], [2, 0], [2, 1], [1, 1]]]);
    const rings = [...area.outline, ...area.holes, ...area.zips.flatMap((z) => (
      z.geometry.type === "Polygon" ? z.geometry.coordinates : z.geometry.coordinates.flat()))];
    for (const ring of rings) expect(ring.at(-1)).toEqual(ring[0]);
  });
  it("covers exactly the ZIP codes the Alerts tab accepts", () => {
    expect(area.zips.map((z) => z.zip).sort()).toEqual(Object.keys(zipIndex.zips).sort());
    expect(sources["alert-zips"].features).toHaveLength(area.zips.length);
    expect(sources["alert-zip-points"].features).toHaveLength(area.zips.length);
  });
  it("grays out everything but the area", () => {
    const [outside] = sources["alert-mask"].features;
    expect(outside.geometry.coordinates).toHaveLength(1 + area.outline.length);
    expect(outside.geometry.coordinates[0][0]).toEqual([-180, -85]);
    expect(sources["alert-outline"].features).toHaveLength(area.outline.length + area.holes.length);
  });
  it("puts every ZIP code's label inside that ZIP code", () => {
    for (const { zip, label } of area.zips) expect(zipAtPlace(area, label[0], label[1])).toBe(zip);
  });
  it("finds the ZIP code of a place, and none outside", () => {
    expect(zipAtPlace(area, -96.87, 32.78)).toBe("75212");
    expect(zipAtPlace(area, -97.33, 32.75)).toBe(null); // Fort Worth
    expect(zipAtPlace(area, -95.37, 29.76)).toBe(null); // Houston
  });
  it("gives a ZIP code's box, or null for one that is not covered", () => {
    const [w, s, e, n] = zipBounds(area, "75212");
    expect(w).toBeLessThan(-96.87);
    expect(e).toBeGreaterThan(-96.87);
    expect(s).toBeLessThan(32.78);
    expect(n).toBeGreaterThan(32.78);
    expect(zipBounds(area, "77001")).toBe(null);
    expect(zipBounds(null, "75212")).toBe(null);
  });
  it("lies inside the box it states", () => {
    const [w, s, e, n] = area.bounds;
    for (const { zip } of area.zips) {
      const b = zipBounds(area, zip);
      expect(b[0] >= w - 1e-6 && b[1] >= s - 1e-6 && b[2] <= e + 1e-6 && b[3] <= n + 1e-6, zip).toBe(true);
    }
  });
});
