import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { gunzipSync } from "node:zlib";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { tileUrl } from "./tractTiles.js";

const PUBLIC = fileURLToPath(new URL("../../../public", import.meta.url));
/** The site's own tiles, from disk. */
const load = vi.fn(async (z, x, y) => gunzipSync(readFileSync(PUBLIC + tileUrl(z, x, y))));
/** A tile with one tract, drawn by these commands. */
function smallTile(commands) {
  const part = (field, bytes) => [8 * field + 2, bytes.length, ...bytes];
  const tract = part(2, [8, 1, ...part(4, commands)]);
  return new Uint8Array(part(3, [...part(1, new TextEncoder().encode("tracts")), ...tract, 40, 128, 64]));
}

// Where the Census Bureau's geocoder (geocoding.geo.census.gov) puts each address,
// and in which tract. The Bureau's exact shapes, tl_2026_48_tract.zip, say the same.
const PLACES = [
  ["1100 Congress Ave, Austin (Texas State Capitol)", 30.276442, -97.739754, "48453000700"],
  ["901 Bagby St, Houston (City Hall)", 29.760724, -95.369483, "48201980700"],
  ["300 Alamo Plaza, San Antonio (the Alamo)", 29.425849, -98.486843, "48029110100"],
  ["1601 E NASA Pkwy, Houston (Space Center Houston)", 29.548807, -95.097974, "48201341302"],
  ["300 N Highland Ave, Marfa (county courthouse)", 30.313231, -104.02124, "48377950100"],
  ["1001 E Elizabeth St, Brownsville (City Hall)", 25.902403, -97.49949, "48061014001"],
  ["812 N 16th St, Orange (City Hall)", 30.097005, -93.747024, "48361020900"],
  ["505 S 2nd St, Texline", 36.380516, -103.02837, "48111950100"],
  // The center of a neighboring tract is nearer to these.
  ["1500 Marilla St, Dallas (City Hall)", 32.776661, -96.795839, "48113020402"],
  ["1520 K Ave, Plano (City Hall)", 33.020387, -96.699167, "48085032003"],
  ["300 N Campbell St, El Paso (City Hall)", 31.761282, -106.48525, "48141002100"],
  ["1201 Leopard St, Corpus Christi (City Hall)", 27.796346, -97.403085, "48355001100"],
  ["100 S Monroe St, Eagle Pass (City Hall)", 28.705965, -100.500516, "48323950500"],
  ["340 E Main St, Fredericksburg (Nimitz Museum)", 30.272236, -98.868197, "48171950401"],
];
const DALLAS = [32.776661, -96.795839];

let tractAt;
beforeEach(async () => {
  load.mockClear();
  vi.resetModules(); // it keeps the last tile it read
  ({ tractAt } = await import("./tractAt.js"));
});
afterEach(() => vi.unstubAllGlobals());

describe("tractAt", () => {
  it("finds the tract of an address", async () => {
    for (const [name, lat, lon, geoid] of PLACES) expect(await tractAt(lat, lon, { load }), name).toBe(geoid);
  });
  it("keeps places apart that are looked up at the same time", async () => {
    const found = await Promise.all(PLACES.map(([, lat, lon]) => tractAt(lat, lon, { load })));
    expect(found).toEqual(PLACES.map(([, , , geoid]) => geoid));
  });
  it("tells a town from the tract around it", async () => {
    expect(await tractAt(30.9499, -95.9116, { load })).toBe("48313000400"); // Madisonville
    for (const lon of [-95.9489, -95.8427]) expect(await tractAt(30.9617, lon, { load })).toBe("48313000200");
  });
  it("finds every part of a tract that a tile holds in pieces", async () => {
    // Northward in Madison County, along a tile's side that a tract border weaves across.
    const found = [];
    for (const lat of [30.86, 30.915, 30.95, 31, 31.04]) found.push(await tractAt(lat, -95.985, { load }));
    expect(found).toEqual(["48313000200", "48313000300", "48313000200", "48313000300", "48313000200"]);
    expect(load).toHaveBeenCalledTimes(1);
  });
  it("finds the same tract on both sides of a tile's edge", async () => {
    for (const lon of [-95.62501, -95.625, -95.62499]) expect(await tractAt(29.6, lon, { load })).toBe("48157672100");
    expect(load.mock.calls.map(([z, x, y]) => `${z}/${x}/${y}`)).toEqual(["10/239/423", "10/240/423"]);
  });
  it("gives a place just outside Texas the nearest tract, and one farther away none", async () => {
    // Over the Rio Grande from Laredo: 65 m from this tract, 208 m from one that the tile lists before it.
    expect(await tractAt(27.4995, -99.5046, { load })).toBe("48479001900");
    expect(await tractAt(36.2, -103.0434, { load })).toBe("48111950100"); // 212 m west of the Panhandle
    expect(await tractAt(36.2, -103.0442, { load })).toBeNull(); // 284 m
    expect(await tractAt(31.744, -106.485, { load })).toBeNull(); // Ciudad Juárez, 411 m
  });
  it("finds the tract of the sea at the end of Galveston's pier", async () => {
    expect(await tractAt(29.285, -94.7875, { load })).toBe("48167990000");
  });
  it("reads a tile once for places in the same town", async () => {
    expect(await tractAt(...DALLAS, { load })).toBe("48113020402");
    expect(await tractAt(32.812911, -96.936827, { load })).toBe("48113014903"); // Irving
    expect(load).toHaveBeenCalledTimes(1);
  });
  it("answers null, without a tile, where no tract can be", async () => {
    const odd = [
      [NaN, -97], [31, NaN], [undefined, undefined], [null, null], ["31", -97], [Infinity, -97], [31, -Infinity],
      [90, -97], [-90, -97], [0, 0], [40.7, -74],
      [180 - DALLAS[0], DALLAS[1]], // over the pole and down to the same height
    ];
    for (const [lat, lon] of odd) expect(await tractAt(lat, lon, { load }), `${lat}, ${lon}`).toBeNull();
    expect(load).not.toHaveBeenCalled();
  });
  it("asks for the site's own tile, and stops when it is no longer wanted", async () => {
    const fetch = vi.fn(async (url, { signal }) => {
      signal.throwIfAborted();
      return new Response(readFileSync(PUBLIC + url));
    });
    vi.stubGlobal("fetch", fetch);
    await expect(tractAt(...DALLAS, { signal: AbortSignal.abort() })).rejects.toThrow("aborted");
    expect(await tractAt(...DALLAS, { signal: new AbortController().signal })).toBe("48113020402");
    expect(fetch.mock.calls.map(([url]) => url)).toEqual(Array(2).fill("/tracts/v1/10/236/413.pbf"));
  });
  it("rejects when there is no tile to be had, and asks again the next time", async () => {
    const offline = async () => { throw new TypeError("offline"); };
    await expect(tractAt(...DALLAS, { load: offline })).rejects.toThrow("offline");
    expect(await tractAt(...DALLAS, { load })).toBe("48113020402");
  });
  it("rejects a tile that is damaged or something else, and does not keep it", async () => {
    const bytes = await load(10, 236, 413);
    const bad = [
      [new ArrayBuffer(0), "no tracts in it"],
      [new Uint8Array(1000), "no tracts in it"],
      [new Uint8Array(1000).fill(255), "cut short"],
      [new TextEncoder().encode("<!doctype html>"), "not a tract tile"],
      ...[1, 10, 1000, 10_000].map((length) => [bytes.subarray(0, length), "cut short"]),
      [smallTile([9, 0, 0, 26, 2, 2]), "cut short"], // says three lines, holds one
    ];
    for (const [tile, why] of bad) {
      await expect(tractAt(...DALLAS, { load: async () => tile })).rejects.toThrow(`Tract tile 10/236/413: ${why}`);
    }
    expect(await tractAt(...DALLAS, { load })).toBe("48113020402");
  });
});
