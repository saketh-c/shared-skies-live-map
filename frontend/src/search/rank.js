/**
 * Puts the places found for a search in a useful order. The place search
 * matches words but does not say which match is meant: "love field" also brings
 * hotels, bus stops and signs that have the words in their names.
 */
import { cityIn, withoutState } from "./texasPlaces.js";
import { isFiller, plain, shorten, STREET_WORDS, words } from "./words.js";

// Things that stand at a place, or are named after one.
const SMALL_THINGS = new Set((
  "parking lot garage sign map entrance exit gate stop shuttle bus atm kiosk restroom restrooms heliport helipad platform "
  + "marker monument plaque pavilion booth storage booster shop gift taxi rental valet dock trailhead baggage ticketing tour"
).split(" "));
const LODGING = new Set((
  "inn suites suite hotel hotels motel lodge lodging hilton marriott hyatt aloft courtyard springhill towneplace fairfield residence "
  + "ramada wyndham sheraton westin hampton oyo crowne holiday quinta studio baymont doubletree sonesta radisson candlewood staybridge "
  + "homewood microtel wingate econo extended western airbnb flixbus greyhound tesla supercharger"
).split(" "));
// What a thing is: it says little that the typed words lack these ("ross perot museum", "texas a&m").
const KINDS = new Set((
  "airport arena college coliseum elem high school sr middle hosp intl isd lake library mall medical ctr memorial mission "
  + "museum park regional stadium state texas univ zoo"
).split(" "));

/** Whether every typed word is in the text; the last one may be half typed. */
const holds = (inText, typed) => typed.every((w, i) => (
  inText.includes(w) || (i === typed.length - 1 && inText.some((t) => t.startsWith(w)))
));

/** Whether a name says that the place is a `kind`: "Hobby Airport", "University of Houston", not "Airport Chapel". */
const isA = (kind, name) => {
  const all = words(name.split(/ (?:of|for|at) | - |[/(|]/)[0]);
  return all[all.length - 1] === kind;
};

/** The first letters of a name's words: "smu" for Southern Methodist University. */
const initials = (name) => plain(name).split(" ").filter((w) => !isFiller(w)).map((w) => w[0]).join("");

/** `text` without `part` at its beginning or end. */
function without(text, part) {
  if (!part || text === part) return text;
  if (text.startsWith(`${part} `)) return text.slice(part.length + 1);
  return text.endsWith(` ${part}`) ? text.slice(0, -part.length - 1) : text;
}

/**
 * Whether a place is in the city that was typed (1), so close to it that its
 * address may name that city (0: Highland Park for Dallas, Harris County for
 * Houston), or somewhere else (-1). `context` is the place's own city or county.
 */
function nearCity(context, city, list) {
  if (context === city.short) return 1;
  const own = list.byName.get(context) ?? list.counties.find((c) => context === `${c.short} county`);
  if (!own) return -1;
  const [w, s, e, n] = city.bounds;
  const reach = own.kind === "county" ? own.bounds : [own.lon, own.lat, own.lon, own.lat];
  return reach[0] < e + 0.12 && reach[2] > w - 0.12 && reach[1] < n + 0.1 && reach[3] > s - 0.1 ? 0 : -1;
}

/**
 * The places of `found` with `score` (up to 100), `sure` (Enter may go there
 * without asking) and `named` (the text is in the name), best first, without
 * doubles. `list`: the Texas places, once loaded.
 */
export function rankPlaces(text, found, list = null) {
  const all = words(withoutState(text));
  const typed = all.filter((w) => !isFiller(w));
  const typedText = typed.join(" ");
  const last = all[all.length - 1] ?? "";
  const number = /^\d+[a-z]?$/.test(all[0] ?? "") && all.length > 1 ? all[0] : null;
  const split = list && cityIn(text, list);
  const cityShort = split?.city.short ?? null;
  const core = split ? split.rest.filter((w) => !isFiller(w)) : typed;
  const coreText = core.join(" ");
  const street = all.some((w) => STREET_WORDS.has(w));
  const kind = core.length === 1 && KINDS.has(core[0]) ? core[0] : null;

  const scored = found.map((place, i) => {
    const order = place.order ?? i; // where the place search had it
    const nameWords = words(place.name).filter((w) => !isFiller(w));
    const nameText = nameWords.join(" ");
    const context = shorten(plain(place.context));
    // The city may be part of the name: "Dallas Love Field", "Houston Zoo", "Texas A&M".
    const own = without(without(nameText, cityShort ?? context), "texas");
    // "Westlake High School" is in Austin, not in Westlake: with the whole name typed, the city in it proves little.
    const there = split ? Math.max(nearCity(context, split.city, list), nameText === typedText ? 0 : -1) : 1;
    const extra = nameWords.filter((w) => !cityShort?.split(" ").includes(w)
      && !all.includes(w) && !(last && w.startsWith(last)));

    const contextWords = context.split(" ");
    const penalty = extra.reduce((sum, w) => sum + (KINDS.has(w) || contextWords.includes(w) ? 0.7 : 2), 0);
    let score;
    let named = true;
    if ([nameText, own].some((t) => t === typedText || t === coreText)) score = 92;
    else if (kind && holds(nameWords, core)) score = isA(kind, place.name) ? 82 : 68;
    else if ([nameText, own].some((t) => t.startsWith(typedText) || t.startsWith(coreText))) score = 81;
    else if (typed.length === 1 && last.length > 1 && initials(place.name).startsWith(last)) score = 90 + penalty;
    else if (holds(nameWords, core)) score = 74;
    else if (holds([...nameWords, ...contextWords], typed)) score = 64;
    // The rest match by another name of theirs, so the first of them is a good
    // one; but a missing "am" is no other name, only letters found somewhere.
    else {
      named = false;
      score = core.some((w) => w.length < 3 && !nameWords.includes(w)) ? 50 : 79 + penalty - order * 3;
    }

    score -= penalty + order * 0.4;
    if (split) score += { 1: 5, 0: -6, [-1]: -16 }[there];
    if (place.km != null) score -= Math.min(9, place.km / 12);
    if (place.source === "foursquare") score -= 6;
    if (place.source === "geonames") score -= kind ? 12 : 7; // many are long gone
    if (/[@#(|]| - [NSEW]\b/.test(place.name)) score -= 12;
    if (extra.some((w) => SMALL_THINGS.has(w))) score -= 14;
    if (extra.some((w) => LODGING.has(w))) score -= 16;
    if (kind === "airport" && extra.includes("intl")) score += 4;
    if (place.kind === "area") score += named ? 5 : -10;
    if (place.kind === "street") score += street && !number ? 12 : -10;
    if (place.kind === "address") score += number && nameWords[0] === number ? 12 : -22;
    else if (number) score -= 14;

    const sure = score > 66 && there >= 0 && (place.kind !== "address" || nameWords[0] === number);
    return { ...place, context: list?.byName.get(context)?.name ?? place.context, score, sure, named };
  });

  const seen = new Set();
  return scored.sort((a, b) => b.score - a.score).filter((p) => {
    const key = `${plain(p.name)}|${p.context}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

/** The city list's finds and the ranked places as one list of at most `most`. */
export function mergePlaces(own, places, most = 7) {
  const fromList = own.slice(0, places.length ? 4 : most);
  // A neighborhood or a shop with a city's name comes after the city: "San Antonio" in El Paso.
  const city = new Map(fromList.filter((c) => c.kind === "city").reverse().map((c) => [plain(c.name), c.score - 1]));
  const others = places.map((p) => ({ ...p, score: Math.min(p.score, city.get(plain(p.name)) ?? 100) }));
  return [...fromList, ...others].sort((a, b) => b.score - a.score).slice(0, most);
}
