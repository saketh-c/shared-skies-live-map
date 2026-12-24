/**
 * Airports, colleges and big hospitals of Texas (data/known_places.json, built
 * by pipeline/place_list). The place search does not say how well known a place
 * is: for "austin airport" it has bus stops, for "md anderson" a library. So
 * these are found in the page itself, before anything else of their kind.
 */
import { endsShortened, isFiller, plain, shorten, shortFormsOf, words } from "./words.js";

// What each group is called, besides the words in its names.
const KINDS = {
  airports: ["airport", "intl", "airfield"],
  colleges: ["univ", "college", "campus", "school"],
  hospitals: ["hosp", "medical", "ctr", "health", "clinic"],
};
// Words that many names share: "Cook Children's" is Cook Children's Medical Center.
const COMMON = new Set([...Object.values(KINDS).flat(), "texas", "state", "memorial", "regional", "system", "community", "main", "natl", "municipal", "county"]);

// Without a word for the kind of place these mean something larger, or something else: "north texas", "permian basin",
// "houston downtown".
const VAGUE = /^(?:(?:[nsew]|[ns][ew]|(?:n )?central|western|southern)(?: central)?(?: texas)?|(?:texas )?(?:permian basin|rio grande valley|coastal bend|s plains|texoma)|valley|christian|methodist|baptist|childrens|womans|technical|.* (?:city|downtown))$/;

const spoken = (text) => words(text).filter((w) => !isFiller(w));
const initials = (text) => plain(text).split(" ").filter((w) => !isFiller(w)).map((w) => w[0]).join("");
const same = (a, b) => a.join(" ") === b.join(" ");

/** The list in the form findKnown() searches. */
export const prepareKnown = (known) => Object.entries(KINDS).flatMap(([group, kinds]) => (known[group] ?? []).map(([name, city, lat, lon, others], order) => ({
  kind: "place", name, context: city, lat, lon, group, order, kinds,
  city: spoken(city), initials: initials(name),
  forms: [name, ...others].map((form) => ({ text: spoken(form).join(" "), words: spoken(form), of: / of /.test(plain(form)) })),
  spelled: [name, ...others].map(plain), all: [name, ...others].map((form) => ` ${shorten(plain(form))} `).join(),
})));

/**
 * How well a place fits the typed words, the last of which may be `half` typed: 99 for its whole name, 0 for not at all.
 * `of`: what was typed after an "of".
 */
function fit(typed, half, { group, forms, kinds, city, initials: letters }, of = null) {
  const last = typed[typed.length - 1];
  const home = city.join(" ");
  const has = (all, w) => all.includes(w) || (half && w === last && all.some((x) => x.startsWith(w)));
  const withKind = typed.some((w) => kinds.includes(w));
  // "utmb", "sfa nacogdoches"
  let best = typed[0].length > 2 && letters.startsWith(typed[0]) && typed.slice(1).every((w) => has(city, w)) ? 97 : 0;
  forms.forEach((form, i) => {
    // "university of h" is on the way to the University of Houston, not to University Hospital.
    if (of && !form.of && !home.startsWith(of) && !of.startsWith(home)) return;
    const own = typed.filter((w) => !city.includes(w) || form.words.includes(w)); // "rice houston"
    const said = own.filter((w) => !COMMON.has(w));
    const needed = form.words.filter((w) => !COMMON.has(w));
    let score = 0;
    const letter = half && last.length === 1; // "texas s" is not yet South Texas College
    if (same(typed, form.words) || same(own, form.words)) score = 99;
    else if (!own.every((w) => has(form.words, w) || has(kinds, w))) return;
    else if (group === "colleges" && ["univ", "college"].some((w) => typed.includes(w) && !form.words.includes(w))) score = 80; // UT Dallas is no "dallas college"
    // Nothing but common words is missing: "parkland hospital", "rice". Without the kind of place it may be something
    // else that has this name, as White Rock is a lake before it is a hospital.
    else if (said.length && !letter && same(said, needed)) score = (withKind ? 98 : i ? 92 : 95) - (form.words.length - said.length) * 0.2;
    else if (form.text.startsWith(typed.join(" "))) score = !i ? 91 : group === "airports" ? 88 : 86; // "love f"
    // A first name is missing: "preston smith airport", "heights hospital". Whole words only: Anton is a town, not San
    // Antonio's airport.
    else if (withKind && said.length && ` ${form.text} `.includes(` ${own.join(" ")} `)) score = 96;
    else if (withKind && own.length) score = 89;
    best = Math.max(best, score);
  });
  return best;
}

const KIND_WORDS = ["airport", "campus", "center", "clinic", "college", "health", "hospital", "international", "medical", "memorial", "regional", "university"];

/**
 * The well-known places for a text, best first and the biggest first among
 * equals. A text that only names a city, or only a kind of place, is about none
 * of them; one of several common words has to be the beginning of the name:
 * "university of texas". `town`: the one that the text names besides.
 */
export function findKnown(text, list, town = null) {
  const typed = spoken(text);
  const letters = typed.join("").length;
  if (!list.known.length || letters < 2) return [];
  const asTyped = plain(text);
  const short = shorten(asTyped);
  // "parkland h" is on the way to "parkland hospital" or "parkland health".
  const last = typed[typed.length - 1];
  const half = !endsShortened(asTyped) && (last.length > 2 || typed.length > 1);
  const kinds = half ? KIND_WORDS.filter((w) => w.startsWith(last)).map(shorten) : [];
  const finished = [...new Set([...kinds, ...(half ? shortFormsOf(last) : [])])].map((end) => [...typed.slice(0, -1), end]);
  const telling = (kinds.length ? typed.slice(0, -1) : typed).some((w) => !COMMON.has(w));
  // "austin", or "fort wor" on the way to Fort Worth; "uh" is no Uhland
  const isCity = list.cities.slice(0, letters < 3 ? 100 : 900).some((c) => c.short.startsWith(short) || c.plain.startsWith(asTyped));
  const least = isCity || letters < 3 ? 99 : telling ? 1 : typed.length > 1 ? 91 : 99;
  // Grayson College has its name from the county, but Baylor County is less known than the university.
  const county = list.counties.find((c) => c.short === short);
  const larger = VAGUE.test(short) || county?.rank < 200;
  const of = shorten(/ of (.+)$/.exec(asTyped)?.[1] ?? "");
  const ending = isFiller(short.split(" ").pop());
  const article = town && isFiller(town.short.split(" ")[0]);
  const found = [];
  for (const place of list.known) {
    // "Del Rio hospital" is not about the Rio Grande Regional one.
    if (article && place.context !== town.name && !place.all.includes(` ${town.short} `)) continue;
    // "white rock la" is on the way to a lake, "university of texas at" to several of these.
    if (ending && !`,${place.all}`.includes(`, ${short}`)) continue;
    // One or two letters have to begin a word of the name itself: "el paso c" is on the way to its Community College, not to UTEP.
    const few = last.length < 3;
    const ways = finished.filter((way) => !few || place.forms.some((form) => form.words.includes(way[way.length - 1])));
    // They can mean many things, so that a name with just these letters comes first: "harris c" is Harris County.
    const most = few && !place.spelled.some((name) => name.startsWith(asTyped)) ? 80 : 99;
    const base = Math.max(fit(typed, half, place, of), ...ways.map((way) => Math.min(most, fit(way, false, place, of))));
    if (base < least) continue;
    // DAL is an airport, but whoever types "dal" is on the way to Dallas.
    const code = isCity && letters < 4;
    // Many cities have a "medical center"; the one with "Hospital" behind it is in Odessa.
    const vague = base < 99 && (larger || (county && base < 92) || (!telling && place.group === "hospitals"));
    found.push({
      ...place, score: (code ? 65 : vague ? 78 : base) - Math.min(0.9, place.order * 0.03), sure: !vague,
      exact: !code && !vague && base > 95 && !(half && few && typed.length > 1 && fit(typed, false, place) < 96), whole: base === 99,
    });
  }
  return found.sort((a, b) => b.score - a.score).slice(0, 4)
    .map(({ name, context, lat, lon, score, sure, exact, whole }) => ({ kind: "place", name, context, lat, lon, score, sure, exact, whole }));
}
