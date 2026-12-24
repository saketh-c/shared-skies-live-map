import { readdirSync, readFileSync, statSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { gunzipSync, gzipSync } from "node:zlib";
import { describe, expect, it, vi } from "vitest";
import index from "../../data/tract_tiles.json";
import {
  loadTile, registerTractTiles, tileExists, tilesInView, tileUrl, TRACT_BOUNDS, tractNumber, unpack,
} from "./tractTiles.js";

const ROOT = fileURLToPath(new URL(`../../../public/tracts/${index.version}/`, import.meta.url));
const listed = Object.entries(index.tiles).flatMap(([z, columns]) => Object.entries(columns).flatMap(
  ([x, rows]) => rows.flatMap(([first, last]) => Array.from({ length: last - first + 1 }, (_, i) => `${z}/${x}/${first + i}`)),
));
const [z, x, y] = listed.at(-1).split("/").map(Number);
const empty = [z, 0, 0]; // in the Pacific
const bytes = (text) => new TextEncoder().encode(text);
const text = (buffer) => new TextDecoder().decode(buffer);
const packed = (s) => { const b = gzipSync(bytes(s)); return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength); };
const reply = (body, { status = 200, type = "application/octet-stream" } = {}) => ({
  ok: status < 400, status, headers: new Headers({ "content-type": type }), arrayBuffer: async () => body,
});

describe("the tile files", () => {
  it("are exactly the ones in the index", () => {
    const found = readdirSync(ROOT, { recursive: true }).map(String).filter((f) => f.endsWith(".pbf")).map((f) => f.slice(0, -4).replaceAll("\\", "/"));
    expect(found.sort()).toEqual([...listed].sort());
  });
  it("are gzip files small enough to travel fast", () => {
    for (const tile of listed) {
      const path = `${ROOT}${tile}.pbf`;
      expect(statSync(path).size, tile).toBeLessThan(500_000);
      const file = readFileSync(path);
      expect(file[0] === 0x1f && file[1] === 0x8b, tile).toBe(true);
    }
    expect(gunzipSync(readFileSync(`${ROOT}${listed[0]}.pbf`)).length).toBeGreaterThan(100);
  }, 30_000); // reads all of them, which a busy machine may take its time over
});

describe("loadTile", () => {
  it("unpacks what the site serves, whether or not a server already did", async () => {
    expect(text(await loadTile(z, x, y, { fetchImpl: async () => reply(packed("tile")) }))).toBe("tile");
    expect(text(await loadTile(z, x, y, { fetchImpl: async () => reply(bytes("tile").buffer) }))).toBe("tile");
    expect((await unpack(new ArrayBuffer(0))).byteLength).toBe(0);
  });
  it("answers a tile that holds nothing without asking for it", async () => {
    const fetchImpl = vi.fn();
    expect(tileExists(...empty)).toBe(false);
    expect((await loadTile(...empty, { fetchImpl })).byteLength).toBe(0);
    expect(fetchImpl).not.toHaveBeenCalled();
  });
  it("tries again after a failure", async () => {
    const fetchImpl = vi.fn()
      .mockRejectedValueOnce(new TypeError("offline"))
      .mockResolvedValueOnce(reply(null, { status: 503 }))
      .mockResolvedValueOnce(reply(bytes("<!doctype html>").buffer, { type: "text/html; charset=utf-8" }))
      .mockResolvedValueOnce(reply(packed("tile")));
    expect(text(await loadTile(z, x, y, { fetchImpl, retryMs: [1, 1, 1] }))).toBe("tile");
    expect(fetchImpl).toHaveBeenCalledTimes(4);
    expect(fetchImpl.mock.calls.map(([url, init]) => [url, init.cache])).toEqual([
      [tileUrl(z, x, y), undefined], ...Array(3).fill([tileUrl(z, x, y), "reload"]),
    ]);
  });
  it("gives up with the reason after the last try", async () => {
    const fetchImpl = vi.fn(async () => reply(null, { status: 500 }));
    await expect(loadTile(z, x, y, { fetchImpl, retryMs: [1] })).rejects.toThrow("HTTP 500");
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });
  it("stops at once when the tile is no longer wanted", async () => {
    const ctrl = new AbortController();
    const fetchImpl = vi.fn(async () => { throw new TypeError("offline"); });
    const tile = loadTile(z, x, y, { signal: ctrl.signal, fetchImpl, retryMs: [60_000] });
    setTimeout(() => ctrl.abort(), 5);
    await expect(tile).rejects.toThrow();
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });
  it("serves the engine's own address", async () => {
    let handler;
    registerTractTiles({ addProtocol: (name, fn) => { expect(name).toBe("tracts"); handler = fn; } });
    const { data } = await handler({ url: `tracts://${empty.join("/")}` }, new AbortController());
    expect(data.byteLength).toBe(0);
  });
});

describe("tilesInView", () => {
  it("lists only existing tiles, at a zoom that exists", () => {
    for (const zoom of [1, 5.6, 9.99, 14]) {
      const tiles = tilesInView(TRACT_BOUNDS, zoom);
      expect(tiles.length).toBeGreaterThan(0);
      for (const [tz, tx, ty] of tiles) {
        expect(tz).toBe(Math.min(index.maxzoom, Math.max(index.minzoom, Math.floor(zoom))));
        expect(tileExists(tz, tx, ty)).toBe(true);
      }
    }
  });
  it("covers the whole state", () => {
    const at = listed.filter((tile) => tile.startsWith("6/"));
    expect(tilesInView(TRACT_BOUNDS, 6).map((tile) => tile.join("/")).sort()).toEqual(at.sort());
  });
});

describe("tractNumber", () => {
  it("is the Census Bureau's name for the tract", () => {
    expect(tractNumber("48001950401")).toBe("9504.01");
    expect(tractNumber("48113012208")).toBe("122.08");
    expect(tractNumber("48201100000")).toBe("1000");
    expect(tractNumber(48001000100)).toBe("1");
  });
});
