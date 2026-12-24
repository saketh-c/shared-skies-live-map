/**
 * One search over everything the box understands: coordinates, census tracts,
 * the page's own list of cities, counties and ZIP codes, and the place search
 * for all other places. Every result is
 *   {kind, name, context?, score, sure, lat?, lon?, bounds?, geoid?, id?}
 * where `sure` says that Enter may go there without asking. A result without
 * lat and lon has an `id` that locate() turns into a position.
 */
import { patience } from "../utils/patience.js";
import { inTexas } from "../utils/texas.js";
import { tractNumber } from "../components/map/tractTiles.js";
import { parseCoordinates, showCoordinates } from "./coordinates.js";
import { findKnown } from "./known.js";
import { cityElsewhere } from "./outside.js";
import { mergePlaces, rankPlaces } from "./rank.js";
import { locatePlace, searchPlaces, stadiaOpen, suggestPlaces } from "./stadia.js";
import { areaOf, cityIn, findPlaces, withoutApartment, withoutState } from "./texasPlaces.js";
import { asksNearMe, inEnglish, lookedUp, onNumberedRoad, placeIn, plain, respell, shorten, singular, withoutKind, withoutTopic } from "./words.js";

const API_BASE = import.meta.env?.VITE_API_URL || "";
const MIN_LETTERS = 3;
const SERVER_PATIENCE_MS = 12000;
const CLEAR = 80; // a place with this score has the typed name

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
      score: 100, sure: all.length === 1, exact: true,
    }));
}

/** "City of Dallas" and "Austin city" without that word, unless it belongs to the name as in Texas City. */
function withoutCity(text, list) {
  const typed = plain(withoutState(text));
  const [, whole, before] = /^(?:the )?(?:city|town|village|ciudad|municipio) (?:of|de) (.+)$|^(.+) city$/.exec(typed) ?? [];
  const find = (name) => list.byName.get(shorten(name));
  const named = whole ? find(whole) : before && !find(typed) && find(before);
  return named && (whole || named.rank < 900) ? named.name : text;
}

/** Cities, counties, ZIP codes and well-known places for a text, and the city outside Texas that has this name. */
function findHere(typed, list) {
  const text = withoutCity(typed, list);
  let own = findPlaces(text, list);
  const place = placeIn(text);
  // "air quality in lubbock": what is left has to be the whole name, since "Near Southside" is a name, too.
  if (!own.length && place) own = findPlaces(place, list).filter((p) => p.exact);
  const elsewhere = cityElsewhere(text, own[0]?.exact);
  const known = text === typed ? findKnown(place, list, cityIn(place, list)?.city) : []; // "city of Rice"
  if (known.length) own = own.filter((p) => !p.guess); // "love f" is no misspelled Live Oak
  return [...(elsewhere ? [elsewhere] : []), ...own, ...known].sort((a, b) => b.score - a.score);
}

/** What can be answered in the page itself, at once. `list` is null until the places have loaded. */
export function searchHere(text, { list = null, tracts = [] } = {}) {
  const at = parseCoordinates(text);
  if (at) return [{ kind: "coordinates", name: showCoordinates(at), ...at, score: 100, sure: true, exact: true, outside: !inTexas(at.lat, at.lon) }];
  const found = findTracts(text, tracts);
  return found.length || !list ? found : findHere(text, list);
}

/** Whether the place search could add something to `here`. Of an address it needs the beginning of the street, too. */
export const wantsMore = (text, here) => stadiaOpen() && lookedUp(text).length >= MIN_LETTERS && /\p{L}/u.test(text)
  && !/^\s*\d+[a-z]?\s+\S{1,2}$/i.test(text) && !here.some((p) => p.exact && ["zip", "tract", "coordinates"].includes(p.kind));

const isAddress = (text) => /^\s*\d+[a-z]?\s+[a-z]/i.test(text);

/**
 * Other ways to write an address that was not found: with the other names of its
 * road, without a direction, and without the town. `street`: the address without
 * its town if that is known; or else the last word is left out, since of "797
 * sam bass rd round" the city is not finished yet.
 */
function otherWays(address, street = address.replace(/[\s,]+\S+$/, "")) {
  const bare = address.replace(/^(\d+[a-z]?)\s+(?:[nsew]|north|south|east|west)\.?\s+/i, "$1 ");
  const ways = [address, street].flatMap((way) => onNumberedRoad(way)?.ways ?? []);
  return [...new Set([...ways, bare, street])].filter((way) => way !== address);
}

const fits = (place) => !!place?.sure && place.named;

/**
 * What the place search has for `text`, ranked. It wants every word in the
 * name, which hides the best known places: "houston airport" brings the hotels
 * but not Hobby, "texas a&m" no university. So unless the first answer is a
 * clear one, a thing in a city is also looked up by itself, close to that city,
 * and a name with "Texas" also without it. `asked`: look only for this wording;
 * `towns`: only for a town; `still()`: whether the answer is still wanted.
 */
async function look(text, list, near, { asked = null, towns = false, still = () => true } = {}) {
  const split = list && cityIn(text, list);
  const thing = singular((split?.thing ?? text).replace(/^texas (?=\S)/i, ""));
  const found = new Map();
  let ranked = [];
  let failed = null;
  let answered = false;
  const ask = async (words, focus) => {
    if (answered && !still()) return;
    try {
      const answer = await suggestPlaces(words, focus, towns);
      answer.forEach((place, order) => {
        if (!found.has(place.id)) found.set(place.id, { ...place, order, from: focus && split?.city.short });
      });
      answered = true;
    } catch (e) { failed ??= e; }
    ranked = rankPlaces(text, [...found.values()], list);
  };
  const around = split?.city ?? near;
  await ask(asked ?? withoutApartment(text), around);
  if (!asked && !towns) {
    const clear = fits(ranked[0]) && ranked[0].score > CLEAR;
    if (!clear && thing.length >= MIN_LETTERS && thing !== withoutApartment(text)) await ask(thing, around);
    // Austin College is in Sherman.
    if (split?.first && !ranked.some((p) => p.complete)) await ask(text, null);
  }
  if (!answered) throw failed;
  return ranked;
}

/**
 * The places for `text`: {places, text, respelled}, where `text` is what was
 * looked up in the end, and `respelled` the typed words without their mistakes
 * if it took that. A search that finds nothing fitting is tried in other words:
 * in English, repaired, without middle initials, and without the kind of place,
 * since the "northpark mall" is called NorthPark Center. Asking again for the
 * same words costs nothing. `still()`: whether the answer is still wanted.
 */
export async function searchAround(text, { list = null, near = null, still = () => true } = {}) {
  const typed = text.trim().replace(/\s+/g, " ");
  const query = lookedUp(typed);
  if (!query) return { places: [], text: typed };
  const split = list && cityIn(query, list);
  const english = (words) => inEnglish(words, list?.articles);
  const tries = [];
  const add = (words, how = {}) => { if (words && (words !== query || how.asked || how.towns)) tries.push({ words, ...how }); };

  if (withoutTopic(typed) !== typed) add(typed, { exactly: true, inName: true }); // "smoke shop dallas"
  if (withoutState(query) !== query && !/\d/.test(query)) add(query, { towns: true, exactly: true }); // "Brock, TX"
  if (isAddress(query)) otherWays(withoutState(query), split?.thing).forEach((asked) => add(query, { asked }));
  add(english(query), { translated: true });
  add(placeIn(query));
  let last = query;
  for (const boldly of [false, true]) {
    const respelled = respell(placeIn(query), list?.nameWords, boldly, list?.townWords);
    last = respelled ?? last;
    if (respelled) add(english(respelled) ?? respelled, { respelled });
  }
  add(query.replace(/(\s)[a-z]\.?(?=\s)/gi, "").replace(/^[a-z]\.?\s+/i, "")); // "R C Barton" is on record as Barton
  // Cedar Creek Lake is on record as a reservoir.
  add(/\blake\b/i.test(query) ? query.replace(/\blake\b/i, "reservoir") : query.replace(/\breservoir\b/i, "lake"), { exactly: true });
  const kindless = withoutKind(last);
  if (kindless) add(kindless.rest, { also: kindless.also });
  if (query.length < typed.length) add(typed);
  if (!/\d/.test(query)) add(query, { towns: true });

  // "Centro de Austin" is its downtown, although there are places called Centro.
  const downtown = /^(?:el )?centro /i.test(query) && /^centro(?: de)?$/.test(split?.rest.join(" "));
  let best = downtown ? { places: [], text: query } : { places: await look(query, list, near, { still }), text: query };
  // The whole name of a town is not another word for something else: Highland Park is no "Highland", Del Rio no "river".
  if (list && findHere(query, list)[0]?.exact) return best;
  for (const { words, asked, towns, exactly, inName, translated, respelled, also } of tries) {
    if (!still()) break;
    const [now] = best.places;
    if (fits(now) && !translated && (!exactly || now.complete)) continue;
    const all = await look(words, list, near, { asked, towns, still }).catch(() => []);
    const places = also ? all.filter((p) => p.kind === "place" && also.test(p.name)) : all;
    const [first] = places;
    // What is sure already gives way only to a whole name, or to an English one that fits better: Lago Vista is no Lake
    // Vista. Without the kind of place in it nothing is better: the Cowboys Stadium goes by another name now.
    const wins = inName ? first?.named : exactly ? first?.whole : translated ? first?.score > now?.score + 4 || (first?.complete && !now?.complete) : !also && first?.named;
    const better = !now ? first && (!exactly || wins) : first?.sure && (!now.sure || wins);
    const known = !asked && !towns && !also && list && findHere(words, list)[0]?.exact;
    if (better || known) best = { places, text: words, respelled };
    if (known) break;
  }
  // Without a position "near me" names no place.
  if (asksNearMe(typed) && !near) best.places = best.places.map((p) => ({ ...p, sure: false }));
  return best;
}

/**
 * What an answer for "dallas z" says about "dallas zoo", while the one for that is
 * on its way. If nothing fits the letters that came or went since, it stays as it
 * is for the moment, rather than leaving the list empty.
 */
function meanwhile(text, more, list) {
  const fitting = rankPlaces(lookedUp(text), more.places, list).filter(fits);
  if (fitting.length || !(text.startsWith(more.for) || more.for.startsWith(text))) return fitting;
  return more.places.map((p) => ({ ...p, sure: false }));
}

/** Everything found, best first. `more`: the answer of searchAround(), also one for an earlier text. */
export function combine(text, here, more, list = null) {
  if (!more) return here;
  const current = more.for === text;
  const places = current ? more.places : meanwhile(text, more, list);
  const own = current && more.text !== text.trim() && list ? findHere(more.text, list) : here;
  const rows = mergePlaces(own.length ? own : here, places);
  // When an address is not on record, the air of its town is the next best thing.
  const area = current && list && !rows.some((p) => p.sure) && areaOf(more.text, list);
  return area && !rows.some((p) => p.kind === area.kind && p.name === area.name) ? [...rows.slice(0, 6), { ...area, score: 0, sure: false }] : rows;
}

/** The server's lookup: slower, needs the exact name, and works when the place search does not. */
async function askServer(text, lang) {
  const res = await fetch(`${API_BASE}/api/geocode?q=${encodeURIComponent(text.slice(0, 100))}&mode=submit`, {
    headers: { "Accept-Language": lang === "es" ? "es" : "en" }, signal: patience(SERVER_PATIENCE_MS),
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
  const query = lookedUp(text);
  if (!query) return [];
  let failed = null;
  if (stadiaOpen() && (isAddress(query) || plain(query).includes(" "))) {
    try {
      // It always finds something, if need be the city; only what has the typed name is an answer.
      const places = rankPlaces(query, await searchPlaces(withoutApartment(query)), list).filter((p) => p.named && p.score > 58);
      if (places.length) return places;
    } catch (e) { failed = e; }
  }
  try {
    return await askServer(query, lang);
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
