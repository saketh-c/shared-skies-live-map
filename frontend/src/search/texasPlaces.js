/**
 * Every city, county and ZIP code in Texas (data/places.json, built by
 * pipeline/place_list). They are found in the page itself: at once, without a
 * server, and also when misspelled.
 */
import { prepareKnown } from "./known.js";
import { endsShortened, forgiven, isFiller, plain, shorten, slips } from "./words.js";

const box = (lat, lon, [w, s, e, n]) => [lon + w / 100, lat + s / 100, lon + e / 100, lat + n / 100];

/** The list in the form findPlaces() and findKnown() search. */
export function prepare({ counties, cities, zips }, known = {}) {
  const named = (name) => ({ name, plain: plain(name), short: shorten(plain(name)) });
  // A county is as well known as its biggest city; the cities are in the order of their size.
  const firstCity = counties.map(() => cities.length);
  cities.forEach(([, county], rank) => { firstCity[county] = Math.min(firstCity[county], rank); });
  const countyList = counties.map(([name, lat, lon, ...sides], i) => (
    { kind: "county", ...named(name), county: name, rank: firstCity[i], lat, lon, bounds: box(lat, lon, sides) }
  ));
  const cityList = cities.map(([name, county, kind, lat, lon, ...sides], rank) => (
    { kind: kind ? "community" : "city", ...named(name), county: counties[county][0], rank, lat, lon, bounds: box(lat, lon, sides) }
  ));
  const zipList = zips.map(([zip, city, county, lat, lon, ...sides]) => (
    { kind: "zip", name: zip, city: cities[city]?.[0] ?? null, county: counties[county][0], lat, lon, bounds: box(lat, lon, sides) }
  ));
  const byName = new Map();
  cityList.forEach((c) => { if (!byName.has(c.short)) byName.set(c.short, c); });
  // "sugarland", "roundrock"
  cityList.forEach((c) => { const joined = c.plain.replaceAll(" ", ""); if (!byName.has(joined)) byName.set(joined, c); });
  const knownList = prepareKnown(known);
  // Words of the better known names, for repairing other searches.
  const nameWords = [...cityList.slice(0, 400), ...knownList].flatMap((p) => plain(p.name).split(" ")).filter((w) => w.length > 3);
  // No word of any town or county is a misspelled one: Buna is not Buda.
  const townWords = new Set([...cityList, ...countyList].flatMap((p) => p.plain.split(" ")));
  // "el paso", "la porte": the article belongs to the name.
  const articles = cityList.map((c) => /^(?:el|la|los|las) \S+/.exec(c.plain)?.[0]).filter(Boolean);
  return {
    counties: countyList, cities: cityList, zips: zipList, zipByName: new Map(zipList.map((z) => [z.name, z])), byName,
    known: knownList, nameWords: [...new Set(nameWords)], townWords, articles: new Set(articles),
  };
}

let loading = null;
/** Resolves to the prepared list; a failed download is tried again at the next call. */
export function loadPlaces() {
  loading ??= Promise.all([import("../data/places.json"), import("../data/known_places.json").catch(() => ({}))])
    .then(([places, known]) => prepare(places.default, known.default)).catch((e) => { loading = null; throw e; });
  return loading;
}

// Not "rm": 13450 RM 620 is on a Ranch Road.
const APARTMENT = /[\s,]+(?:#|(?:apt|apartment|unit|suite|ste|bldg|building|floor|room|lot|apto|depto)\b\.?)\s*#?\s*[\w-]+/i;
const AFTER_CITY = /(?:[\s,]+(?:tex(?:as?)?|tx|tejas|usa?|united states|\d{5}(?:-\d{4})?)|,\s*te?)\.?$/i; // also on the way to "Texas"

// "600 Congress Ave suit"
const APARTMENT_BEGUN = /(\s(?:st|street|ave|avenue|rd|road|dr|drive|blvd|boulevard|ln|lane|way|pkwy|parkway|hwy|highway|ct|court|cir|circle|pl|place|trl|trail|loop)\.?),?\s+(?:#|ap|apt|apar\w*|un|uni|unit|su|sui|suit|suite|ste|bl|bldg?)\.?$/i;

/** An address without its apartment, which the place search does not know. */
export const withoutApartment = (text) => (/^\s*\d/.test(text) ? text.replace(APARTMENT, "").replace(APARTMENT_BEGUN, "$1") : text).trim();

/** A search without what an address has after the city: state, ZIP code, country. */
export function withoutState(text) {
  let rest = withoutApartment(text);
  while (AFTER_CITY.test(rest) && plain(rest.replace(AFTER_CITY, ""))) rest = rest.replace(AFTER_CITY, "");
  return rest;
}

const OF_COUNTY = /^(?:(?:county of|condado de|condado) (.+)|(.+?) (?:county|cnty|co|condado))$/;
const ON_THE_WAY = /^(.+) c(?:ou|oun|ount)?$/; // to "county"

// 0 for the biggest city up to about 1 for the smallest place.
export const obscurity = (rank) => Math.log10(rank + 1) / 3.3;

/**
 * How well a name fits what was typed, 0 to 100, or 0 for not at all. Names
 * that start with it come before names in which a later word does.
 */
function fit(typed, typedShort, { plain: name, short }) {
  if (name === typed || short === typedShort || name === `the ${typed}`) return 100; // "woodlands"
  const begin = ` ${typedShort}${endsShortened(typed) ? " " : ""}`;
  if (name.startsWith(typed) || ` ${short} `.startsWith(begin)) return 86;
  if (typed.length > 2 && (name.includes(` ${typed}`) || ` ${short} `.includes(begin))) return 70;
  const joined = typed.replaceAll(" ", ""); // "mc kinney", "el paso" as "elpaso"
  return joined.length > 3 && name.replaceAll(" ", "") === joined ? 95 : 0;
}

/**
 * Cities, counties and ZIP codes for the typed text, best first, each with
 * `score` (0 to 100), `sure`: whether Enter may go there without asking, and
 * `exact`: whether it is the whole name.
 */
export function findPlaces(text, list) {
  const all = plain(text);
  const zip = /^(?:(?:zip|zip code|codigo postal|cp|zipcode|tx|texas) )?(\d{3,5})(?: \d{1,4})?(?: tx| texas)?$/.exec(all);
  if (zip) {
    if (zip[1].length === 5) {
      const exact = list.zipByName.get(zip[1]);
      return exact ? [{ ...exact, score: 100, sure: true, exact: true }] : [];
    }
    return list.zips.filter((z) => z.name.startsWith(zip[1])).slice(0, 6).map((z, i) => ({ ...z, score: 60 - i, sure: false }));
  }
  // "Plano 75024", "Plano, TX 75024" or "75024 Plano": the ZIP code says it best. A number in front of a street is a house number.
  const withZip = /^(?:([a-z ]+?)(?: tx| texas)? (\d{5})|(\d{5}) ([a-z ]+?)(?: tx| texas)?)$/.exec(all);
  if (withZip) {
    const found = list.zipByName.get(withZip[2] ?? withZip[3]);
    if (found && list.byName.has(shorten(withZip[1] ?? withZip[4]))) return [{ ...found, score: 100, sure: true, exact: true }];
  }
  // "Austin, TX 787": the ZIP codes of the city, and the city itself. Loop 610 and Spur 97 are roads, although there are
  // towns with these names, and 610 is no beginning of a ZIP code in Texas.
  const [, town, digits] = /^(?!(?:loop|spur) )([a-z ]+?)(?: tx| texas)? (7(?:[5-9]\d{0,2})?|8(?:85?\d?)?)$/.exec(all) ?? [];
  const home = town && list.byName.get(shorten(town));
  if (home) {
    const inside = list.zips.filter((z) => z.name.startsWith(digits) && z.city === home.name).slice(0, 5);
    return [{ ...home, score: 75, sure: true }, ...inside.map((z, i) => ({ ...z, score: 70 - i, sure: false }))];
  }
  const typed = plain(withoutState(text));
  if (typed.length < 2 || /\d/.test(all) || text.includes("&")) return []; // "a&m" is not Amarillo

  // "Frisco, Collin County, TX"
  const inside = / (?:county|cnty|co)$/.test(typed) && list.cities.find((c) => typed.startsWith(`${c.plain} `) && shorten(typed.slice(c.plain.length + 1).replace(/ \w+$/, "")) === shorten(plain(c.county)));
  if (inside) return [{ ...inside, score: 100, sure: true, exact: true }];

  const county = OF_COUNTY.exec(typed);
  const countyName = county && (county[1] ?? county[2]);
  const found = [];
  const add = (places, name, less, half = false) => {
    const nameShort = shorten(name);
    for (const place of places) {
      const base = fit(name, nameShort, place);
      if (!base) continue;
      // The best known place first; a small one that only starts like the text far below a landmark.
      const known = obscurity(place.rank);
      const score = base - less - known * (base === 100 ? 10 : 22);
      found.push({ ...place, score, sure: base >= 86, exact: base === 100 && !half });
    }
  };
  if (countyName) add(list.counties, countyName, -10); // "Tarrant County" is the county before it is its college
  if (typed.endsWith(" co")) add(list.cities, typed, 0); // The Colony, Copperas Cove
  if (!countyName) {
    add(list.cities, typed, 0);
    add(list.counties, typed, 6);
    const half = ON_THE_WAY.exec(typed)?.[1];
    if (half) add(list.counties.filter((c) => c.plain === half), half, typed.endsWith(" c") ? 10 : 0, true);
    // "Padre Island" and "South Padre" are what people call South Padre Island.
    const called = !found.some((p) => p.exact) && found.find((p) => /^(?:north|south|east|west) \w+ \w+$/.test(p.plain)
      && (p.plain.endsWith(` ${typed}`) || (typed.includes(" ") && p.plain.startsWith(`${typed} `))));
    if (called) Object.assign(called, { score: called.score + 25, sure: true });
  }

  // Nothing is spelled like that: the nearest names, the well known ones first.
  // With the state behind it ("Piano, TX") a city is meant, however it is spelled.
  if (!found.length && typed.length > 3) {
    const wanted = countyName || typed;
    const stated = typed !== plain(withoutApartment(text));
    const most = forgiven(wanted.length) + (stated && wanted.length > 5 ? 1 : 0);
    for (const place of countyName ? list.counties : list.cities) {
      const n = slips(wanted, place.plain, most, wanted.length > 4 && !stated);
      if (n > most) continue;
      const known = obscurity(place.rank);
      const other = place.plain[0] === wanted[0] ? 0 : 0.7;
      // One slip in a long word is hardly another name: "nacodoches" is Nacogdoches, whatever else is spelled like that.
      const slip = n + other === 1 && wanted.length > 6 && place.plain.length - wanted.length < 2 && place.rank < 400;
      const score = 96 - (n + other) * 8 - known * (slip ? 0 : 34) + (stated ? 18 : 0);
      if (score > 48) found.push({ ...place, score, sure: score > 60, guess: true });
    }
  }
  return found.sort((a, b) => b.score - a.score).slice(0, 6);
}

/**
 * The Texas city that a search names besides something else, at its end or its
 * beginning ("zoo in fort worth", "austin library"), and the words without it:
 * `rest` in their short form, `thing` as they were typed. `first`: the city stands
 * at the beginning, where it is often a part of the name ("Austin College"). A
 * ZIP code at the end stands for its city.
 */
export function cityIn(text, list) {
  const typed = withoutState(text).split(/[\s,]+/).filter(plain);
  const all = typed.map((w) => shorten(plain(w)));
  const address = /^\d/.test(all[0] ?? "");
  let best = null;
  for (let n = Math.min(3, all.length - 1); n > 0; n--) {
    for (const [from, to] of [[0, -n], [n, all.length]]) {
      const name = from ? all.slice(0, n) : all.slice(-n);
      const city = list.byName.get(name.join(" "));
      const rest = all.slice(from, to);
      // Any town can end an address, but a street needs a name, too: "500 Oak Grove" has no town.
      if (!city || (city.rank >= 900 && !address) || rest.every((w) => isFiller(w) || (address && /^\d/.test(w)))) continue;
      const thing = typed.slice(from, to);
      while (isFiller(plain(thing[0]))) thing.shift();
      while (isFiller(plain(thing[thing.length - 1]))) thing.pop();
      // The longest name counts ("library big spring" is not in Spring), and the end before the beginning when the city
      // there is better known: "river oaks houston".
      if (!best || (!from && best.first && city.rank < best.city.rank)) best = { city, rest, thing: thing.join(" "), first: from > 0 };
    }
  }
  if (best) return best;
  const zip = list.zipByName.get(/\D(\d{5})(?:-\d{4})?$/.exec(text.trim())?.[1]);
  return zip?.city && !all.every(isFiller) ? { city: list.byName.get(shorten(plain(zip.city))), rest: all, thing: typed.join(" "), first: false } : null;
}

/** The ZIP code or the city in a search, for when what else it names can't be found. */
export const areaOf = (text, list) => (
  list.zipByName.get(/\D(\d{5})(?:-\d{4})?(?:,? *(?:usa?|united states))?$/i.exec(text.trim())?.[1]) ?? cityIn(text, list)?.city ?? null
);
