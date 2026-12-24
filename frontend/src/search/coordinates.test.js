import { describe, expect, it } from "vitest";
import { parseCoordinates, showCoordinates } from "./coordinates.js";

describe("parseCoordinates", () => {
  it.each([
    "30.2672, -97.7431", "30.2672 -97.7431", "(30.2672, -97.7431)", "30.2672,-97.7431", "30.2672; \u221297.7431",
    "-97.7431, 30.2672", // longitude first
    "30.2672, 97.7431", // without the minus sign
    "30.2672° N, 97.7431° W", "N 30.2672 W 97.7431", "97.7431 W, 30.2672 N", "30.2672 N 97.7431 O",
    "lat 30.2672, lon -97.7431", "latitude: 30.2672 longitude: -97.7431",
    "30°16'01.9\"N 97°44'35.2\"W", "30° 16.032' N, 97° 44.586' W", "30\u00b016\u203202\u2033N, 97\u00b044\u203235\u2033W",
    "30.2672\u00ba, -97.7431\u00ba", // the sign after the 1 in "1º"
  ])("reads %s", (text) => {
    const at = parseCoordinates(text);
    expect(at.lat).toBeCloseTo(30.2672, 3);
    expect(at.lon).toBeCloseTo(-97.7431, 3);
  });
  it("reads whole degrees with a sign or both sides", () => {
    for (const text of ["32, -97", "32 N 97 W", "32\u00b0N, 97\u00b0W"]) expect(parseCoordinates(text), text).toEqual({ lat: 32, lon: -97 });
  });
  it("keeps places elsewhere where they are", () => {
    expect(parseCoordinates("40.7128, -74.0060")).toEqual({ lat: 40.7128, lon: -74.006 });
    expect(parseCoordinates("48.8566, 2.3522")).toEqual({ lat: 48.8566, lon: 2.3522 });
  });
  it.each(["", "75201", "192.13", "30 97", "1500 Marilla St", "2300 W Main St, Richardson", "95.5, 200.1", "Tract 192.13", "I-35 30.5", "101 W 34", "30 N 97"])(
    "is null for %j", (text) => expect(parseCoordinates(text)).toBeNull(),
  );
  it("shows them with five decimals at most", () => expect(showCoordinates({ lat: 30.26720001, lon: -97.5 })).toBe("30.2672, -97.5"));
});
