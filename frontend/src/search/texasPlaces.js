/**
 * Every city, county and ZIP code in Texas (data/places.json, built by
 * pipeline/place_list). They are found in the page itself: at once, without a
 * server, and also when misspelled.
 */
import { forgiven, isFiller, plain, shorten, slips } from "./words.js";

const box = (lat, lon, [w, s, e, n]) => [lon + w / 100, lat + s / 100, lon + e / 100, lat + n / 100];

/** The list in the form findPlaces() searches. */
export function prepare({ counties, cities, zips }) {
  const named = (name) => ({ name, plain: plain(name), short: shorten(plain(name)) });
  const countyList = counties.map(([name, lat, lon, ...sides]) => (
    { kind: "county", ...named(name), county: name, lat, lon, bounds: box(lat, lon, sides) }
  ));
  const cityList = cities.map(([name, county, kind, lat, lon, ...sides], rank) => (
    { kind: kind ? "community" : "city", ...named(name), county: counties[county][0], rank, lat, lon, bounds: box(lat, lon, sides) }
  ));
  const zipList = zips.map(([zip, city, county, lat, lon, ...sides]) => (
    { kind: "zip", name: zip, city: cities[city]?.[0] ?? null, county: counties[county][0], lat, lon, bounds: box(lat, lon, sides) }
  ));
  const byName = new Map();
  cityList.forEach((c) => { if (!byName.has(c.short)) byName.set(c.short, c); });
  // Words of the better known cities' names, for repairing other searches.
  const cityWords = [...new Set(cityList.slice(0, 400).flatMap((c) => c.plain.split(" ")).filter((w) => w.length > 3))];
  return { counties: countyList, cities: cityList, zips: zipList, zipByName: new Map(zipList.map((z) => [z.name, z])), byName, cityWords };
}

let loading = null;
/** Resolves to the prepared list; a failed download is tried again at the next call. */
export function loadPlaces() {
  loading ??= import("../data/places.json").then((m) => prepare(m.default)).catch((e) => { loading = null; throw e; });
  return loading;
}

const APARTMENT = /[\s,]+(?:#|(?:apt|apartment|unit|suite|ste|bldg|building|floor|rm|room|lot|apto|depto)\b\.?)\s*#?\s*[\w-]+/i;
const AFTER_CITY = /[\s,]+(?:texas|tx|tejas|usa?|united states|\d{5}(?:-\d{4})?)\.?$/i;

/** An address without its apartment, which the place search does not know. */
export const withoutApartment = (text) => (/^\s*\d/.test(text) ? text.replace(APARTMENT, "") : text).trim();

/** A search without what an address has after the city: state, ZIP code, country. */
export function withoutState(text) {
  let rest = withoutApartment(text);
  while (AFTER_CITY.test(rest) && plain(rest.replace(AFTER_CITY, ""))) rest = rest.replace(AFTER_CITY, "");
  return rest;
}

const OF_COUNTY = /^(?:(?:county of|condado de|condado) (.+)|(.+?) (?:county|cnty|co|condado))$/;

// 0 for the biggest city up to about 1 for the smallest place.
const obscurity = (rank) => Math.log10(rank + 1) / 3.3;

/**
 * How well a name fits what was typed, 0 to 100, or 0 for not at all. Names
 * that start with it come before names in which a later word does.
 */
function fit(typed, typedShort, { plain: name, short }) {
  if (name === typed || short === typedShort) return 100;
  if (name.startsWith(typed) || short.startsWith(typedShort)) return 86;
  if (typed.length > 2 && (name.includes(` ${typed}`) || short.includes(` ${typedShort}`))) return 70;
  const joined = typed.replaceAll(" ", ""); // "mc kinney", "el paso" as "elpaso"
  return joined.length > 3 && name.replaceAll(" ", "") === joined ? 95 : 0;
}

/**
 * Cities, counties and ZIP codes for the typed text, best first, each with
 * `score` (0 to 100) and `sure`: whether Enter may go there without asking.
 */
export function findPlaces(text, list) {
  const all = plain(text);
  const zip = /^(?:(?:zip|zip code|codigo postal|cp|zipcode|tx|texas) )?(\d{3,5})(?: \d{1,4})?(?: tx| texas)?$/.exec(all);
  if (zip) {
    if (zip[1].length === 5) {
      const exact = list.zipByName.get(zip[1]);
      return exact ? [{ ...exact, score: 100, sure: true }] : [];
    }
    return list.zips.filter((z) => z.name.startsWith(zip[1])).slice(0, 6).map((z, i) => ({ ...z, score: 60 - i, sure: false }));
  }
  // "Plano 75024", "Plano, TX 75024" or "75024 Plano": the ZIP code says it best. A number in front of a street is a house number.
  const withZip = /^(?:([a-z ]+?)(?: tx| texas)? (\d{5})|(\d{5}) ([a-z ]+?)(?: tx| texas)?)$/.exec(all);
  if (withZip) {
    const found = list.zipByName.get(withZip[2] ?? withZip[3]);
    if (found && list.byName.has(shorten(withZip[1] ?? withZip[4]))) return [{ ...found, score: 100, sure: true }];
  }
  const typed = plain(withoutState(text));
  if (typed.length < 2 || /\d/.test(all)) return [];

  const county = OF_COUNTY.exec(typed);
  const countyName = county && (county[1] ?? county[2]);
  const found = [];
  const add = (places, name, less) => {
    const nameShort = shorten(name);
    for (const place of places) {
      const base = fit(name, nameShort, place);
      if (!base) continue;
      // The best known place first; a small one that only starts like the text far below a landmark.
      const known = place.rank == null ? 0.55 : obscurity(place.rank);
      const score = base - less - known * (base === 100 ? 10 : 22);
      found.push({ ...place, score, sure: base >= 86 });
    }
  };
  if (countyName) add(list.counties, countyName, 0);
  else {
    add(list.cities, typed, 0);
    add(list.counties, typed, 8);
  }

  // Nothing is spelled like that: the nearest names, the well known ones first.
  if (!found.length && typed.length > 3) {
    const wanted = countyName || typed;
    const most = forgiven(wanted.length);
    for (const place of countyName ? list.counties : list.cities) {
      const n = slips(wanted, place.plain, most, wanted.length > 4);
      if (n > most) continue;
      const known = place.rank == null ? 0.3 : obscurity(place.rank);
      const other = place.plain[0] === wanted[0] ? 0 : 0.7;
      const score = 92 - (n + other) * 8 - known * 32;
      if (score > 48) found.push({ ...place, score, sure: score > 60, guess: true });
    }
  }
  return found.sort((a, b) => b.score - a.score).slice(0, 6);
}

/**
 * The Texas city that a search names besides something else, at its end or its
 * beginning ("zoo in fort worth", "austin library"), and the words without it:
 * `rest` in their short form, `thing` as they were typed. A ZIP code at the end
 * stands for its city.
 */
export function cityIn(text, list) {
  const typed = withoutState(text).split(/[\s,]+/).filter(plain);
  const all = typed.map((w) => shorten(plain(w)));
  let best = null;
  for (let n = Math.min(3, all.length - 1); n > 0; n--) {
    for (const [from, to] of [[0, -n], [n, all.length]]) {
      const name = from ? all.slice(0, n) : all.slice(-n);
      const city = list.byName.get(name.join(" "));
      const rest = all.slice(from, to);
      if (!city || city.rank >= 900 || rest.every(isFiller)) continue;
      const thing = typed.slice(from, to);
      while (isFiller(plain(thing[0]))) thing.shift();
      while (isFiller(plain(thing[thing.length - 1]))) thing.pop();
      // The longest name counts, unless the search ends with a better known city: "river oaks houston".
      if (!best || (!from && city.rank < best.city.rank)) best = { city, rest, thing: thing.join(" ") };
    }
  }
  if (best) return best;
  const zip = list.zipByName.get(/\D(\d{5})(?:-\d{4})?$/.exec(text.trim())?.[1]);
  return zip?.city && !all.every(isFiller) ? { city: list.byName.get(shorten(plain(zip.city))), rest: all, thing: typed.join(" ") } : null;
}
