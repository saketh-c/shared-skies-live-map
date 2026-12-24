import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const answer = (features, status = 200) => new Response(JSON.stringify({ features }), { status });
const ZOO = { properties: { name: "Houston Zoo", layer: "poi", gid: "openstreetmap:venue:way/1", coarse_location: "Houston, TX, USA", distance: 3.2 }, geometry: null };

let fetch;
let stadia;
const asked = (n = 0) => new URL(fetch.mock.calls[n][0]);
beforeEach(async () => {
  vi.resetModules(); // it keeps its answers
  vi.stubGlobal("fetch", fetch = vi.fn(async () => answer([ZOO])));
  stadia = await import("./stadia.js");
});
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe("the place search", () => {
  it("asks for places in Texas, without a key or an exact position", async () => {
    const [zoo] = await stadia.suggestPlaces("houston zoo", { lat: 29.7604, lon: -95.3698 });
    expect(zoo).toEqual({ kind: "place", name: "Houston Zoo", context: "Houston", id: "openstreetmap:venue:way/1", source: "openstreetmap", km: 3.2 });
    expect(asked().origin + asked().pathname).toBe("https://api.stadiamaps.com/geocoding/v2/autocomplete");
    const { "boundary.gid": texas, "focus.point.lat": lat, "focus.point.lon": lon, layers, ...others } = Object.fromEntries(asked().searchParams);
    expect([texas, lat, lon]).toEqual(["whosonfirst:region:85688753", "29.8", "-95.4"]);
    expect(layers).not.toMatch(/locality|county|postalcode/); // the page has its own list of those
    expect(others).toEqual({ text: "houston zoo", size: "20", lang: "en" });
  });
  it("asks for towns alone", async () => {
    fetch.mockResolvedValueOnce(answer([{ properties: { name: "Brock", layer: "locality", gid: "whosonfirst:locality:1", coarse_location: "Texas, USA" }, geometry: null }]));
    expect(await stadia.suggestPlaces("brock", null, true)).toMatchObject([{ kind: "community", name: "Brock", context: "" }]);
    expect(asked().searchParams.get("layers")).toBe("locality");
  });
  it("asks once for the same text", async () => {
    await Promise.all([stadia.suggestPlaces("zoo"), stadia.suggestPlaces("zoo")]);
    await stadia.suggestPlaces("zoo");
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it("asks again after a failure", async () => {
    fetch.mockRejectedValueOnce(new TypeError("offline"));
    await expect(stadia.suggestPlaces("zoo")).rejects.toThrow("offline");
    expect(await stadia.suggestPlaces("zoo")).toHaveLength(1);
    fetch.mockResolvedValueOnce(answer([], 500));
    await expect(stadia.suggestPlaces("museum")).rejects.toThrow("HTTP 500");
    expect(stadia.stadiaOpen()).toBe(true);
  });
  it.each([401, 403, 429])("rests for ten minutes after HTTP %i", async (status) => {
    vi.useFakeTimers();
    fetch.mockResolvedValueOnce(answer([], status));
    await expect(stadia.suggestPlaces("zoo")).rejects.toThrow(`HTTP ${status}`);
    expect(stadia.stadiaOpen()).toBe(false);
    vi.advanceTimersByTime(10 * 60 * 1000);
    expect(stadia.stadiaOpen()).toBe(true);
  });
  it("finds the position of a place", async () => {
    fetch.mockResolvedValueOnce(answer([{ ...ZOO, geometry: { type: "Point", coordinates: [-95.39, 29.71] } }]));
    expect(await stadia.locatePlace(ZOO.properties.gid)).toMatchObject({ lat: 29.71, lon: -95.39 });
    expect(asked().searchParams.get("ids")).toBe(ZOO.properties.gid);
    fetch.mockResolvedValueOnce(answer([]));
    expect(await stadia.locatePlace("gone")).toBeNull();
  });
});
