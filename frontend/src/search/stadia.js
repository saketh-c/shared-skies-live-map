/**
 * Addresses, streets, neighborhoods, schools, hospitals, parks and other places,
 * from the place search of Stadia Maps, who also supply the map's background.
 * The browser asks them directly; like the map tiles, it is allowed by this
 * site's address and needs no key (docs.stadiamaps.com/authentication).
 *
 * It is paid from the same monthly credits as the map tiles: 1 for a look while
 * someone types, 20 for the position of the place they pick, 20 for a full
 * search. When the credits are gone it answers 429, and the search box goes on
 * with the city list and the server's own lookup.
 */
import { patience } from "../utils/patience.js";

const API = "https://api.stadiamaps.com/geocoding/v2/";
const TEXAS = "whosonfirst:region:85688753";
// Cities, counties and ZIP codes come from the page's own list, which only lacks the smallest towns.
const LAYERS = "poi,address,street,neighbourhood,borough";
const TOWNS = "locality";
const ANSWERS = 20; // the most it gives; the good ones are often not among the first
const PATIENCE_MS = 6000;
const PAUSE_MS = 10 * 60 * 1000;
const KEPT = 80;

let pausedUntil = 0;
/** False after a refusal (credits gone, or this address not allowed), for ten minutes. */
export const stadiaOpen = () => Date.now() >= pausedUntil;

const answers = new Map(); // address asked -> promise, the latest last

function ask(path, params) {
  const url = `${API}${path}?${new URLSearchParams(params)}`;
  let answer = answers.get(url);
  answers.delete(url);
  answer ??= (async () => {
    const res = await fetch(url, { signal: patience(PATIENCE_MS) });
    if ([401, 402, 403, 429].includes(res.status)) pausedUntil = Date.now() + PAUSE_MS;
    if (!res.ok) throw new Error(`Place search: HTTP ${res.status}`);
    return (await res.json()).features ?? [];
  })().catch((e) => { answers.delete(url); throw e; });
  answers.set(url, answer);
  if (answers.size > KEPT) answers.delete(answers.keys().next().value);
  return answer;
}

const LAYER_KIND = { address: "address", street: "street", neighbourhood: "area", borough: "area", locality: "community", poi: "place" };

function place({ properties: p, geometry, bbox }) {
  const [lon, lat] = geometry?.coordinates ?? [];
  return {
    kind: LAYER_KIND[p.layer] ?? "place",
    name: p.name,
    context: (p.coarse_location ?? "").replace(/, USA$/, "").replace(/, TX$|^Texas$/, ""),
    id: p.gid,
    source: p.gid.split(":")[0],
    ...(p.distance != null && { km: p.distance }),
    ...(lat != null && { lat, lon }),
    ...(bbox && { bounds: bbox }),
  };
}

/**
 * Places for what has been typed so far. `near`: {lat, lon}, to put close ones
 * first. `towns`: only towns, or else everything but them. They have no position yet.
 */
export async function suggestPlaces(text, near = null, towns = false) {
  const found = await ask("autocomplete", {
    text, "boundary.gid": TEXAS, layers: towns ? TOWNS : LAYERS, size: ANSWERS, lang: "en",
    ...(near && { "focus.point.lat": near.lat.toFixed(1), "focus.point.lon": near.lon.toFixed(1) }),
  });
  return found.map(place);
}

/** Where a suggested place is: {lat, lon, bounds?}, or null. */
export async function locatePlace(id) {
  const [found] = await ask("place_details", { ids: id, lang: "en" });
  const at = found && place(found);
  return at?.lat != null ? at : null;
}

/** A search for a complete address or name, which also works out house numbers that are not on record. */
export async function searchPlaces(text) {
  const found = await ask("search", { text, "boundary.gid": TEXAS, layers: LAYERS, size: 6, lang: "en" });
  return found.map(place).filter((p) => p.lat != null);
}
