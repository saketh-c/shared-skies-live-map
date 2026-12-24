/**
 * Which census tract a place is in, worked out from the tiles the map draws
 * (tractTiles.js). At the closest zoom their borders lie within a few meters of
 * the Census Bureau's. The tract with the nearest center will not do: for about
 * one address in four that is a neighbor.
 *
 * The tiles are Mapbox Vector Tiles, read by hand here:
 * https://github.com/mapbox/vector-tile-spec/tree/master/2.1
 */
import index from "../../data/tract_tiles.json";
import { loadTile, tileExists, TRACT_LAYER } from "./tractTiles.js";

const ZOOM = index.maxzoom;
/**
 * A place outside every tract (on a border bridge, say) gets the nearest one
 * within this share of a tile's width, about 250 m in Texas. A tile shows its
 * surroundings exactly that far (BUFFER in pipeline/tract_tiles/grid.py), so the
 * place's own tile is always enough to find it.
 */
const REACH = 64 / 8192;

/** Reads whole numbers: 7 bits a byte, lowest first; the top bit says that more follow. */
function reader(bytes) {
  let at = 0;
  const number = () => {
    let value = 0;
    // Multiplied, not shifted: a shift works in 32 bits, and a GEOID needs 36.
    for (let unit = 1; ; unit *= 128) {
      if (at === bytes.length) throw new Error("cut short");
      const byte = bytes[at++];
      value += (byte & 127) * unit;
      if (byte < 128) return value;
    }
  };
  const take = (length) => {
    if (length > bytes.length - at) throw new Error("cut short");
    at += length;
    return bytes.subarray(at - length, at);
  };
  return { more: () => at < bytes.length, number, take };
}

/** A message as {field number: [values]}; text and inner messages stay bytes. */
function fields(bytes) {
  const { more, number, take } = reader(bytes);
  const out = {};
  while (more()) {
    const key = number();
    const value = number();
    const kind = key & 7; // 0 is a number; 2 is bytes, and `value` says how many
    if (kind !== 0 && kind !== 2) throw new Error("not a tract tile");
    (out[key >> 3] ??= []).push(kind ? take(value) : value);
  }
  return out;
}

/** A shape's rings, each a flat list x, y, x, y..., from its commands: 1 move, 2 draw lines, 7 close. */
function readRings(commands) {
  const { more, number } = reader(commands);
  const step = () => { const n = number(); return (n >>> 1) ^ -(n & 1); }; // 0, -1, 1, -2, 2...
  const rings = [];
  let x = 0;
  let y = 0;
  while (more()) {
    const command = number();
    if ((command & 7) === 7) continue;
    if ((command & 7) === 1) rings.push([]);
    for (let i = command >> 3; i > 0; i--) {
      x += step();
      y += step();
      rings[rings.length - 1].push(x, y);
    }
  }
  return rings;
}

/** A tile's tracts, and its width in the steps that their rings are counted in. */
function readTile(bytes) {
  // Field 3 of a tile is a layer. Fields 1, 2 and 5 of a layer: its name, a shape, the tile's width.
  for (const part of fields(bytes)[3] ?? []) {
    const layer = fields(part);
    if (new TextDecoder().decode(layer[1][0]) !== TRACT_LAYER) continue;
    const tracts = layer[2].map((shape) => {
      const { 1: [id], 4: [commands] } = fields(shape);
      if (!(id < 1e11)) throw new Error("a tract without its GEOID");
      return { geoid: String(id).padStart(11, "0"), rings: readRings(commands) };
    });
    return { width: layer[5][0], tracts };
  }
  throw new Error("no tracts in it"); // every tile in the list has some
}

/** The squared distance from a point to a tract; 0 inside. */
function distance2(rings, x, y) {
  let inside = false; // even-odd rule over all rings, so holes count as outside
  let least = Infinity;
  for (const ring of rings) {
    // Each side runs from a to b, as seen from the point.
    let ax = ring[ring.length - 2] - x;
    let ay = ring[ring.length - 1] - y;
    for (let i = 0; i < ring.length; i += 2) {
      const bx = ring[i] - x;
      const by = ring[i + 1] - y;
      const dx = bx - ax;
      const dy = by - ay;
      // A line from the point to the east crosses this side.
      if (ay > 0 !== by > 0 && ax > (ay * dx) / dy) inside = !inside;
      // The side comes nearest to the point t of the way from a to b.
      const t = Math.min(1, Math.max(0, -(ax * dx + ay * dy) / (dx * dx + dy * dy)));
      const d = (ax + t * dx) ** 2 + (ay + t * dy) ** 2;
      if (d < least) least = d;
      ax = bx;
      ay = by;
    }
  }
  return inside ? 0 : least;
}

let last = null; // the last tile read: the next place is often in the same town

/**
 * The GEOID of the tract a place is in, or null if there is none within REACH.
 * `lat` and `lon` are numbers, in degrees; anything else gets null. Rejects if the
 * tile cannot be loaded or read, so null never means "not known".
 */
export async function tractAt(lat, lon, { signal, load = loadTile } = {}) {
  if (!Number.isFinite(lat) || !Number.isFinite(lon) || Math.abs(lat) > 90) return null;
  // The place in Web Mercator, counted in tiles.
  const s = Math.sin((lat * Math.PI) / 180);
  const across = ((lon + 180) / 360) * 2 ** ZOOM;
  const down = (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * 2 ** ZOOM;
  const x = Math.floor(across);
  const y = Math.floor(down);
  if (!tileExists(ZOOM, x, y)) return null;

  const name = `${ZOOM}/${x}/${y}`;
  if (last?.name !== name) {
    const bytes = new Uint8Array(await load(ZOOM, x, y, { signal }));
    try {
      last = { name, ...readTile(bytes) };
    } catch (e) {
      throw new Error(`Tract tile ${name}: ${e.message}`);
    }
  }
  // Nothing waits from here on, so `last` is still this tile, even when several
  // places are looked up at once.
  const { width, tracts } = last;
  let nearest = null;
  let least = (REACH * width) ** 2;
  for (const { geoid, rings } of tracts) {
    const d = distance2(rings, (across - x) * width, (down - y) * width);
    if (d === 0) return geoid;
    if (d < least) {
      least = d;
      nearest = geoid;
    }
  }
  return nearest;
}
