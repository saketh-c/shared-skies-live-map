/**
 * The census tract shapes, as vector tiles served with the site
 * (public/tracts, built by pipeline/tract_tiles from the Census Bureau's
 * TIGER/Line file). A tract's feature id is its GEOID as a number.
 *
 * The files are gzip-compressed, and the map engine cannot unpack them itself,
 * so it asks for them through the "tracts://" address handled here. That also
 * lets a dropped connection be retried, and tiles that hold nothing be answered
 * without a request.
 */
import index from "../../data/tract_tiles.json";

export const TRACT_SOURCE = "tracts";
export const TRACT_LAYER = index.layer;
export const COUNTY_LAYER = index.county_layer;
export const TRACT_BOUNDS = index.bounds; // west, south, east, north
const PROTOCOL = "tracts";
const ROOT = `/tracts/${index.version}`;
const RETRY_MS = [400, 1500, 4000];

export const tractSource = {
  type: "vector",
  tiles: [`${PROTOCOL}://{z}/{x}/{y}`],
  minzoom: index.minzoom,
  maxzoom: index.maxzoom,
  bounds: index.bounds,
};

export const tileUrl = (z, x, y) => `${ROOT}/${z}/${x}/${y}.pbf`;

/** Whether the tile holds any tract. */
export function tileExists(z, x, y) {
  return (index.tiles[z]?.[x] ?? []).some(([first, last]) => y >= first && y <= last);
}

/** Unpacks gzip data; returns anything else unchanged (a server may have unpacked it already). */
export async function unpack(buffer) {
  const head = new Uint8Array(buffer, 0, Math.min(2, buffer.byteLength));
  if (head[0] !== 0x1f || head[1] !== 0x8b) return buffer;
  const stream = new Blob([buffer]).stream().pipeThrough(new DecompressionStream("gzip"));
  return new Response(stream).arrayBuffer();
}

const wait = (ms, signal) => new Promise((resolve, reject) => {
  const onAbort = () => { clearTimeout(id); reject(signal.reason); };
  const id = setTimeout(() => { signal?.removeEventListener("abort", onAbort); resolve(); }, ms);
  signal?.addEventListener("abort", onAbort, { once: true });
});

/** One tile's unpacked bytes; empty for a tile that holds nothing. */
export async function loadTile(z, x, y, { signal, fetchImpl = fetch, retryMs = RETRY_MS } = {}) {
  if (!tileExists(z, x, y)) return new ArrayBuffer(0);
  for (let attempt = 0; ; attempt++) {
    try {
      // A retry skips the browser's cache, which may hold the answer that failed.
      const res = await fetchImpl(tileUrl(z, x, y), attempt ? { signal, cache: "reload" } : { signal });
      if (!res.ok) throw new Error(`Tract tile ${z}/${x}/${y}: HTTP ${res.status}`);
      // A missing file can come back as a web page with status 200.
      if (/text\/html/.test(res.headers.get("content-type") ?? "")) {
        throw new Error(`Tract tile ${z}/${x}/${y}: not a tile`);
      }
      return await unpack(await res.arrayBuffer());
    } catch (e) {
      if (signal?.aborted || attempt >= retryMs.length) throw e;
      await wait(retryMs[attempt], signal);
    }
  }
}

/** Lets the engine load tiles from "tracts://z/x/y". */
export function registerTractTiles(maplibregl) {
  maplibregl.addProtocol(PROTOCOL, async ({ url }, controller) => {
    const [z, x, y] = url.slice(PROTOCOL.length + 3).split("/").map(Number);
    return { data: await loadTile(z, x, y, { signal: controller?.signal }) };
  });
}

const tileX = (lon, n) => Math.floor(((lon + 180) / 360) * n);
const tileY = (lat, n) => {
  const s = Math.sin((lat * Math.PI) / 180);
  return Math.floor((0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * n);
};

/** The [z, x, y] of every existing tract tile that a view of `bounds` at `zoom` shows. */
export function tilesInView([west, south, east, north], zoom) {
  const z = Math.min(index.maxzoom, Math.max(index.minzoom, Math.floor(zoom)));
  const n = 2 ** z;
  const out = [];
  for (let x = tileX(west, n); x <= tileX(east, n); x++) {
    for (let y = tileY(north, n); y <= tileY(south, n); y++) {
      if (tileExists(z, x, y)) out.push([z, x, y]);
    }
  }
  return out;
}

const warmed = new Set();
/** Fetches a view's tiles into the browser's cache before the engine asks for them. */
export function warmTiles(bounds, zoom, priority = "low") {
  for (const tile of tilesInView(bounds, zoom)) {
    const url = tileUrl(...tile);
    if (warmed.has(url)) continue;
    warmed.add(url);
    fetch(url, { priority }).then((r) => r.arrayBuffer()).catch(() => warmed.delete(url));
  }
}

/** A tract's official name ("9504.01") from its GEOID: state 2, county 3, tract 4 + 2 digits. */
export function tractNumber(geoid) {
  const code = String(geoid).padStart(11, "0").slice(5);
  const whole = String(Number(code.slice(0, 4)));
  return code.endsWith("00") ? whole : `${whole}.${code.slice(4)}`;
}
