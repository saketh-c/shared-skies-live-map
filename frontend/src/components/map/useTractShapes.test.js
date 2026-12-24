// The fallback map's tract shapes: the site's copy first, then the backend,
// then both again with longer and longer pauses, and nothing at all once the
// map is gone. Run with fake timers and a stand-in for fetch.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ERROR_AFTER,
  RETRY_DELAYS_MS,
  SHAPE_URLS,
  isTractCollection,
  startTractShapesLoad,
} from "./useTractShapes.js";

const [SITE, BACKEND] = SHAPE_URLS;

const SHAPES = {
  type: "FeatureCollection",
  features: [{
    type: "Feature",
    properties: { GEOID: "48001950401", NAME: "Census Tract 9504.01" },
    geometry: { type: "Polygon", coordinates: [[[-95.8, 31.7], [-95.7, 31.7], [-95.7, 31.8], [-95.8, 31.7]]] },
  }],
};

/** A JSON answer. */
const answer = (status, body) => ({ status, ok: status >= 200 && status < 300, json: async () => body });
/** What a static host may send for a missing file: a web page, with status 200. */
const webPage = () => ({
  status: 200,
  ok: true,
  json: async () => JSON.parse("<!DOCTYPE html><html></html>"),
});

// Stands in for fetch: each request waits until the test answers it, and an
// aborted request fails the way the browser's does, with an AbortError.
function fakeFetch() {
  const calls = [];
  const impl = (url, init) => new Promise((resolve, reject) => {
    calls.push({ url, signal: init.signal, resolve, reject });
    init.signal.addEventListener("abort", () => reject(new DOMException("The operation was aborted.", "AbortError")));
  });
  return { impl, calls };
}

/** Runs every promise that is ready; the fake clock does not move. */
const settle = () => vi.advanceTimersByTimeAsync(0);

/** Starts a load whose requests are answered by `reply(url)`, or by hand without one. */
function start(reply) {
  const f = fakeFetch();
  const states = [];
  const impl = reply
    ? (url, init) => { f.calls.push({ url, signal: init.signal }); return Promise.resolve().then(() => reply(url)); }
    : f.impl;
  const load = startTractShapesLoad({ onState: (s) => states.push(s), fetchImpl: impl });
  return { load, states, calls: f.calls, urls: () => f.calls.map((c) => c.url), statuses: () => states.map((s) => s.status) };
}

let warnings;

beforeEach(() => {
  vi.useFakeTimers();
  warnings = vi.spyOn(console, "warn").mockImplementation(() => {});
});

afterEach(() => {
  warnings.mockRestore();
  vi.useRealTimers();
});

describe("isTractCollection", () => {
  it("accepts a FeatureCollection whose tracts have shapes", () => {
    expect(isTractCollection(SHAPES)).toBe(true);
  });

  it.each([
    ["nothing", null],
    ["text", "<!DOCTYPE html>"],
    ["an error answer", { detail: "Statewide GeoJSON not found." }],
    ["another kind of GeoJSON", { ...SHAPES, type: "GeometryCollection" }],
    ["no list of features", { type: "FeatureCollection" }],
    ["features that are not a list", { type: "FeatureCollection", features: { 0: SHAPES.features[0] } }],
    ["an empty list", { type: "FeatureCollection", features: [] }],
    ["a tract without a shape", { type: "FeatureCollection", features: [{ ...SHAPES.features[0], geometry: null }] }],
  ])("refuses %s", (_what, data) => {
    expect(isTractCollection(data)).toBe(false);
  });
});

describe("startTractShapesLoad: where the shapes come from", () => {
  it("asks the site for its own copy, and leaves the backend alone when that works", async () => {
    const { states, urls } = start(() => answer(200, SHAPES));
    await settle();
    expect(SITE).toBe("/tracts/v1/tracts.json");
    expect(urls()).toEqual([SITE]);
    expect(states).toEqual([{ geojson: SHAPES, status: "ready" }]);
    await vi.advanceTimersByTimeAsync(10 * 60 * 1000);
    expect(urls()).toEqual([SITE]);
    expect(vi.getTimerCount()).toBe(0);
    expect(warnings).not.toHaveBeenCalled();
  });

  it("reports nothing before the first answers, so the map says it is loading", async () => {
    const { states, calls } = start();
    await vi.advanceTimersByTimeAsync(60 * 1000);
    expect(calls).toHaveLength(1);
    expect(states).toEqual([]);
  });

  it.each([
    ["is missing (404)", () => answer(404, { detail: "not found" })],
    ["is answered with a web page", webPage],
    ["is JSON, but not shapes", () => answer(200, { ok: true })],
    ["has no tracts", () => answer(200, { type: "FeatureCollection", features: [] })],
    ["has tracts without shapes", () => answer(200, { type: "FeatureCollection", features: [{ type: "Feature", properties: {}, geometry: null }] })],
    ["cannot be reached", () => { throw new TypeError("Failed to fetch"); }],
  ])("asks the backend at once when the site's copy %s", async (_why, siteReply) => {
    const { states, urls } = start((url) => (url === SITE ? siteReply() : answer(200, SHAPES)));
    await settle();
    expect(BACKEND).toMatch(/\/api\/texas\/tracts\/geojson$/);
    expect(urls()).toEqual([SITE, BACKEND]);
    expect(states).toEqual([{ geojson: SHAPES, status: "ready" }]);
    expect(warnings).toHaveBeenCalledTimes(1);
    expect(warnings.mock.calls[0][0]).toContain(SITE);
  });
});

describe("startTractShapesLoad: trying again", () => {
  it("backs off like the predictions: 2, 5, 15 and 30 seconds, then once a minute", async () => {
    expect(RETRY_DELAYS_MS).toEqual([2000, 5000, 15000, 30000, 60000]);
    const { urls } = start(() => answer(503, null));
    await settle();
    let rounds = 1;
    expect(urls()).toEqual([SITE, BACKEND]);
    for (const pause of [2000, 5000, 15000, 30000, 60000, 60000, 60000]) {
      await vi.advanceTimersByTimeAsync(pause - 1);
      expect(urls()).toHaveLength(2 * rounds);
      await vi.advanceTimersByTimeAsync(1);
      rounds += 1;
      expect(urls()).toHaveLength(2 * rounds);
      expect(urls().slice(-2)).toEqual([SITE, BACKEND]);
    }
  });

  it("says it is retrying at first and reports an error from the fourth failed round on", async () => {
    expect(ERROR_AFTER).toBe(4);
    const { states, statuses } = start(() => answer(503, null));
    await settle();
    expect(statuses()).toEqual(["retrying"]);
    await vi.advanceTimersByTimeAsync(2000 + 5000);
    expect(statuses()).toEqual(["retrying", "retrying", "retrying"]);
    await vi.advanceTimersByTimeAsync(15000);
    expect(statuses()).toEqual(["retrying", "retrying", "retrying", "error"]);
    await vi.advanceTimersByTimeAsync(30000);
    expect(statuses().slice(3)).toEqual(["error", "error"]);
    expect(states.every((s) => s.geojson === null)).toBe(true);
  });

  it("draws the map when an answer comes after all, and stops asking", async () => {
    let awake = false;
    const { states, statuses, urls } = start((url) => (awake && url === BACKEND ? answer(200, SHAPES) : answer(503, null)));
    await vi.advanceTimersByTimeAsync(2000 + 5000 + 15000);
    expect(statuses().at(-1)).toBe("error");
    awake = true;
    await vi.advanceTimersByTimeAsync(30000);
    expect(states.at(-1)).toEqual({ geojson: SHAPES, status: "ready" });
    const asked = urls().length;
    await vi.advanceTimersByTimeAsync(10 * 60 * 1000);
    expect(urls()).toHaveLength(asked);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("askNow skips the rest of a pause, without a second round when the pause would have ended", async () => {
    const { load, statuses, urls } = start(() => answer(503, null));
    await vi.advanceTimersByTimeAsync(2000 + 5000); // three failed rounds; 15 s to wait now
    expect(urls()).toHaveLength(6);
    load.askNow();
    await settle();
    expect(urls()).toHaveLength(8);
    expect(statuses()).toHaveLength(4);
    // One pause is running, the fourth (30 s), not the third as well.
    expect(vi.getTimerCount()).toBe(1);
    await vi.advanceTimersByTimeAsync(30000 - 1);
    expect(urls()).toHaveLength(8);
    await vi.advanceTimersByTimeAsync(1);
    expect(urls()).toHaveLength(10);
  });

  it("askNow does nothing while a request is under way, or once the shapes are here", async () => {
    const { load, states, calls } = start();
    load.askNow();
    await settle();
    expect(calls).toHaveLength(1);
    calls[0].resolve(answer(200, SHAPES));
    await settle();
    expect(states).toHaveLength(1);
    load.askNow();
    await settle();
    expect(calls).toHaveLength(1);
    expect(states).toHaveLength(1);
  });
});

describe("startTractShapesLoad: stopping (the map is gone)", () => {
  it("aborts the request under way, and neither asks the backend nor reports", async () => {
    const { load, states, calls, urls } = start();
    expect(calls[0].signal.aborted).toBe(false);
    load.stop();
    expect(calls[0].signal.aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(10 * 60 * 1000);
    expect(urls()).toEqual([SITE]);
    expect(states).toEqual([]);
    expect(vi.getTimerCount()).toBe(0);
    expect(warnings).not.toHaveBeenCalled();
  });

  it("aborts the backend's request the same way", async () => {
    const { load, states, calls } = start();
    calls[0].resolve(webPage());
    await settle();
    expect(calls[1].url).toBe(BACKEND);
    load.stop();
    expect(calls[1].signal.aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(10 * 60 * 1000);
    expect(calls).toHaveLength(2);
    expect(states).toEqual([]);
  });

  it("drops shapes that arrive in the same moment", async () => {
    const { load, states, calls } = start();
    calls[0].resolve(answer(200, SHAPES));
    load.stop();
    await settle();
    expect(states).toEqual([]);
  });

  it("ends a pause for good, and askNow cannot start it again", async () => {
    const { load, statuses, urls } = start(() => answer(503, null));
    await settle();
    expect(statuses()).toEqual(["retrying"]);
    load.stop();
    load.askNow();
    await vi.advanceTimersByTimeAsync(10 * 60 * 1000);
    expect(urls()).toEqual([SITE, BACKEND]);
    expect(statuses()).toEqual(["retrying"]);
    expect(vi.getTimerCount()).toBe(0);
  });
});
