/**
 * One search over everything the box understands: coordinates, census tracts,
 * the page's own list of cities, counties and ZIP codes, and the place search
 * for all other places. Every result is
 *   {kind, name, context?, score, sure, lat?, lon?, bounds?, geoid?, id?}
 * where `sure` says that Enter may go there without asking. A result without
 * lat and lon has an `id` that locate() turns into a position.
 */
import { inTexas } from "../utils/texas.js";
import { tractNumber } from "../components/map/tractTiles.js";
import { parseCoordinates, showCoordinates } from "./coordinates.js";
import { mergePlaces, rankPlaces } from "./rank.js";
import { locatePlace, searchPlaces, stadiaOpen, suggestPlaces } from "./stadia.js";
import { cityIn, findPlaces, withoutApartment } from "./texasPlaces.js";
import { plain, repair, singular } from "./words.js";

const API_BASE = import.meta.env?.VITE_API_URL || "";
const MIN_LETTERS = 3;
const SERVER_PATIENCE_MS = 12000;

/** "48113980700" or "tract 192.13": the page's own data has every tract. */
function findTracts(text, tracts) {
  const geoid = /^48\d{9}$/.exec(text.trim())?.[0];
  const [, number, where] = /^(?:census )?tracto?(?: censal)? (\d{1,4}(?:\.\d{1,2})?)(?![\d.])[\s,]*(.*)$/i.exec(text.trim()) ?? [];
  if (!geoid && !number) return [];
  const county = plain(where ?? "").replace(/ county$/, "");
  return tracts
    .filter((tr) => (geoid ? tr.geoid === geoid : tractNumber(tr.geoid) === number && plain(tr.county ?? "").startsWith(county)))
    .slice(0, 7)
    .map((tr, _, all) => ({
      kind: "tract", name: tractNumber(tr.geoid), context: tr.county, geoid: tr.geoid, lat: tr.lat, lon: tr.lon,
      score: 100, sure: all.length === 1,
    }));
}

/** What can be answered in the page itself, at once. `list` is null until the places have loaded. */
export function searchHere(text, { list = null, tracts = [] } = {}) {
  const at = parseCoordinates(text);
  if (at) return [{ kind: "coordinates", name: showCoordinates(at), ...at, score: 100, sure: true, outside: !inTexas(at.lat, at.lon) }];
  const found = findTracts(text, tracts);
  return found.length || !list ? found : findPlaces(text, list);
}

/** Whether the place search could add something to `here`. */
export const wantsMore = (text, here) => stadiaOpen() && text.trim().length >= MIN_LETTERS && /\p{L}/u.test(text)
  && !here.some((p) => p.score === 100 && ["zip", "tract", "coordinates"].includes(p.kind));

/**
 * What the place search has for `text`, ranked. It wants every word in the
 * name, which hides the best known places: "houston airport" brings the hotels
 * but not Hobby, "texas a&m" no university. So a thing in a city is also looked
 * up by itself, close to that city, and a name with "Texas" also without it.
 */
async function look(text, list, near) {
  const split = list && cityIn(text, list);
  const around = split?.city ?? near;
  const thing = singular((split?.thing ?? text).replace(/^texas (?=\S)/i, ""));
  const answers = await Promise.allSettled([...new Set([withoutApartment(text), thing])].map((words) => suggestPlaces(words, around)));
  if (answers.every((a) => a.reason)) throw answers[0].reason;
  return rankPlaces(text, answers.flatMap((a) => (a.value ?? []).map((place, order) => ({ ...place, order }))), list);
}

/**
 * The places for `text`: {places, text}, where `text` is what was looked up in
 * the end. A search that finds nothing fitting is tried once more with its words
 * repaired. Asking again for the same text costs nothing.
 */
export async function searchAround(text, { list = null, near = null } = {}) {
  const query = text.trim().replace(/\s+/g, " ");
  const places = await look(query, list, near);
  const fixed = places[0]?.sure ? null : repair(query, list?.cityWords);
  if (!fixed) return { places, text: query };
  const second = await look(fixed, list, near);
  const better = second[0]?.sure || (!places.length && second.length) || (list && findPlaces(fixed, list)[0]?.score === 100);
  return better ? { places: second, text: fixed } : { places, text: query };
}

/** Everything found, best first. `more`: the answer of searchAround(), also one for an earlier text. */
export function combine(text, here, more, list = null) {
  if (!more) return here;
  // An answer for "dallas z" still helps while the one for "dallas zoo" is on its way.
  const places = more.for === text ? more.places : rankPlaces(text, more.places, list).filter((p) => p.sure && p.named);
  const own = more.for === text && more.text !== text.trim() && list ? findPlaces(more.text, list) : here;
  return mergePlaces(own.length ? own : here, places);
}

const isAddress = (text) => /^\s*\d+[a-z]?\s+[a-z]/i.test(text);

/** The server's lookup: slower, needs the exact name, and works when the place search does not. */
async function askServer(text, lang) {
  const res = await fetch(`${API_BASE}/api/geocode?q=${encodeURIComponent(text.slice(0, 100))}&mode=submit`, {
    headers: { "Accept-Language": lang === "es" ? "es" : "en" }, signal: AbortSignal.timeout(SERVER_PATIENCE_MS),
  });
  if (!res.ok) throw new Error(`Search: HTTP ${res.status}`);
  return (await res.json()).map((r) => ({
    kind: "place", name: r.name || r.display_name.split(",")[0], lat: Number(r.lat), lon: Number(r.lon), score: 70, sure: true,
    context: r.display_name.split(", ").slice(1).filter((part) => !/^(Texas|United States|\d{5})$/.test(part)).slice(0, 2).join(", "),
  })).filter((r) => inTexas(r.lat, r.lon));
}

/**
 * A full search, for text that no suggestion fits: a complete address, or the
 * exact name of a place. Throws when nobody could be asked.
 */
export async function searchFully(text, { list = null, lang = "en" } = {}) {
  let failed = null;
  if (stadiaOpen() && (isAddress(text) || plain(text).includes(" "))) {
    try {
      // It always finds something, if need be the city; only what has the typed name is an answer.
      const places = rankPlaces(text, await searchPlaces(withoutApartment(text)), list).filter((p) => p.named && p.score > 58);
      if (places.length) return places;
    } catch (e) { failed = e; }
  }
  try {
    return await askServer(text, lang);
  } catch (e) {
    throw failed ?? e;
  }
}

/** The position of a result: itself when it has one already. */
export async function locate(place, { lang = "en" } = {}) {
  if (place.lat != null) return place;
  try {
    const at = stadiaOpen() && await locatePlace(place.id);
    if (at) return { ...place, lat: at.lat, lon: at.lon, bounds: at.bounds };
  } catch { /* the server may know it */ }
  const [at] = await askServer([place.name, place.context].filter(Boolean).join(", "), lang);
  return at ? { ...place, lat: at.lat, lon: at.lon } : null;
}
