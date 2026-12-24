import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ATTRIBUTION, BASEMAP_SOURCE, basemapSource, FIRST_LABEL_LAYER, labelLayers, nameExpression, watchBasemap,
} from "./basemap.js";

describe("place names", () => {
  it("ask for Spanish names in Spanish and fall back to the local one", () => {
    expect(nameExpression("es")).toEqual(["coalesce", ["get", "name:es"], ["get", "name:latin"], ["get", "name"], ""]);
    expect(JSON.stringify(nameExpression("en"))).not.toContain("name:es");
  });
  it("start with the layer that the tracts go under", () => {
    expect(labelLayers("en")[0].id).toBe(FIRST_LABEL_LAYER);
  });
});

describe("watchBasemap", () => {
  let map;
  let handlers;
  let setTiles;
  let clearTiles;
  let waiting; // whether the engine still waits for some basemap tile
  let nextFrame;
  let transform;
  const ask = (url) => transform?.(url);
  const draw = () => { const fn = nextFrame; nextFrame = null; fn?.(); };
  const fire = (type, e) => [...(handlers[type] ?? [])].forEach((fn) => fn(e));
  const failed = (status) => fire("error", { sourceId: BASEMAP_SOURCE, error: { status } });
  const loaded = () => fire("sourcedata", { sourceId: BASEMAP_SOURCE, tile: { state: "loaded" } });
  const flush = async () => { for (let i = 0; i < 6; i++) await Promise.resolve(); };
  beforeEach(() => {
    vi.useFakeTimers();
    handlers = {};
    setTiles = vi.fn();
    clearTiles = vi.fn();
    waiting = false;
    const source = { setTiles };
    map = {
      on: (type, fn) => { (handlers[type] ??= new Set()).add(fn); },
      off: (type, fn) => { handlers[type]?.delete(fn); },
      getSource: () => source,
      isSourceLoaded: () => !waiting,
      style: { tileManagers: { [BASEMAP_SOURCE]: { clearTiles } } },
      setTransformRequest: (fn) => { transform = fn; },
    };
    vi.stubGlobal("document", { hidden: false });
    nextFrame = null; // asked for, and not drawn yet
    vi.stubGlobal("requestAnimationFrame", (fn) => { nextFrame = fn; return 1; });
    vi.stubGlobal("cancelAnimationFrame", () => { nextFrame = null; });
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({ tiles: ["https://second.example/{z}/{x}/{y}"] }) })));
  });
  afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

  it("switches hosts at once when the first one refuses the site", async () => {
    const onSwitch = vi.fn();
    watchBasemap(map, onSwitch);
    failed(401);
    await flush();
    expect(setTiles).toHaveBeenCalledWith(["https://second.example/{z}/{x}/{y}"]);
    expect(onSwitch).toHaveBeenCalledTimes(1);
    expect(clearTiles).not.toHaveBeenCalled(); // tiles already drawn stay until their replacements are in
    failed(401);
    await flush();
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it("puts up with a few passing errors", async () => {
    watchBasemap(map, vi.fn());
    failed(500); failed(500); failed(500); loaded(); failed(500);
    await flush();
    expect(fetch).not.toHaveBeenCalled();
    failed(500); failed(500); failed(500);
    await flush();
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it("switches when the first host never answers, but not before it was asked and the page is seen", async () => {
    watchBasemap(map, vi.fn(), { timeoutMs: 1000 });
    ask("tracts://5/7/12");
    vi.advanceTimersByTime(5000); // no basemap tile asked for: a background tab, or a frame out of sight
    await flush();
    expect(fetch).not.toHaveBeenCalled();
    expect(ask(basemapSource.tiles[0])).toBeUndefined(); // the request itself stays as it is
    document.hidden = true; // looked at only for a moment
    vi.advanceTimersByTime(1000);
    await flush();
    expect(fetch).not.toHaveBeenCalled();
    document.hidden = false;
    draw();
    vi.advanceTimersByTime(1000);
    await flush();
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it("gives up the requests the first host never answered, which the engine would wait for forever", async () => {
    waiting = true;
    clearTiles.mockImplementation(() => expect(map.getSource().tiles).toEqual(["https://second.example/{z}/{x}/{y}"]));
    watchBasemap(map, vi.fn(), { timeoutMs: 1000 });
    ask(basemapSource.tiles[0]);
    vi.advanceTimersByTime(1000);
    await flush();
    expect(clearTiles).toHaveBeenCalledTimes(1);
    expect(clearTiles.mock.invocationCallOrder[0]).toBeLessThan(setTiles.mock.invocationCallOrder[0]);
  });
  it("waits longer on a slow connection, where the map's own tiles are not in either", async () => {
    let busy = true;
    watchBasemap(map, vi.fn(), { timeoutMs: 1000, busy: () => busy });
    ask(basemapSource.tiles[0]);
    vi.advanceTimersByTime(3500);
    await flush();
    expect(fetch).not.toHaveBeenCalled();
    busy = false;
    vi.advanceTimersByTime(500);
    await flush();
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it("ignores other sources, and stops when told to", async () => {
    const stop = watchBasemap(map, vi.fn(), { timeoutMs: 1000 });
    ask(basemapSource.tiles[0]);
    fire("error", { sourceId: "tracts", error: { status: 401 } });
    stop();
    failed(401);
    vi.advanceTimersByTime(5000);
    await flush();
    expect(fetch).not.toHaveBeenCalled();
  });
  it("does not start its clock once stopped", async () => {
    const stop = watchBasemap(map, vi.fn(), { timeoutMs: 1000 });
    stop();
    ask(basemapSource.tiles[0]);
    vi.advanceTimersByTime(5000);
    await flush();
    expect(fetch).not.toHaveBeenCalled();
  });
  it("credits both hosts and OpenStreetMap", () => {
    for (const credits of Object.values(ATTRIBUTION)) {
      expect(credits.some(([name]) => name.includes("OpenStreetMap"))).toBe(true);
      expect(credits.every(([, href]) => href.startsWith("https://"))).toBe(true);
    }
  });
});
