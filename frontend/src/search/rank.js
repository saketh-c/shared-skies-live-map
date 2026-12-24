/**
 * Puts the places found for a search in a useful order. The place search
 * matches words but does not say which match is meant: "love field" also brings
 * hotels, bus stops and signs that have the words in their names.
 */
import { cityIn, obscurity, withoutApartment, withoutState } from "./texasPlaces.js";
import { beginsFiller, DIRECTIONS, isFiller, onNumberedRoad, plain, shorten, shortFormsOf, STREET_WORDS, words } from "./words.js";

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

// Houston calls the Fifth Ward "Greater Fifth Ward", and Dallas has a "Bishop Arts District".
const AREA_WORDS = new Set(["greater", "area", "district", "neighborhood"]);

// "Palo Duro Canyon State Park", after its name or a half-typed one: better known than anything else called so.
const PUBLIC_LAND = /^\w*(?: \w+)? (?:state|natl) (?:park|forest|historic|historical|natural|preserve|recreation|seashore)\b/;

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

const DRAWN = /:(?:relation|way)\//; // the id of a place that is on record with its shape, not only as a point

const KM = 111.2; // in a degree of latitude
/** How far a place is from the middle of a city, or null when that is not known. */
function kmFrom(city, place) {
  if (place.from === city.short) return place.km ?? null;
  return place.lat == null ? null : Math.hypot((place.lat - city.lat) * KM, (place.lon - city.lon) * KM * Math.cos(city.lat / 57.3));
}
/** From the middle of a city to its corners. */
const halfAcross = ({ bounds: [w, s, e, n], lat }) => Math.hypot((n - s) * KM, (e - w) * KM * Math.cos(lat / 57.3)) / 2;

/**
 * The places of `found` with `score` (up to 100), `sure` (Enter may go there
 * without asking), `named` (the text is in the name) and `whole` (it is the
 * name), best first, without doubles. `text`: what was looked up. `list`: the
 * Texas places, once loaded.
 */
export function rankPlaces(text, found, list = null) {
  const road = onNumberedRoad(withoutState(text))?.number;
  // Whether FM 150 is typed as "E FM 150" does not matter: most are on record without it.
  const wayside = (w) => road && DIRECTIONS.has(w);
  const all = words(withoutState(text)).filter((w) => !wayside(w));
  const typed = all.filter((w) => !isFiller(w));
  const typedText = typed.join(" ");
  const last = all[all.length - 1] ?? "";
  const number = /^\d+[a-z]?$/.test(all[0] ?? "") && all.length > 1 ? all[0] : null;
  const split = list && cityIn(text, list);
  const cityShort = split?.city.short ?? null;
  const core = split ? words(split.thing).filter((w) => !isFiller(w) && !wayside(w)) : typed;
  const coreText = core.join(" ");
  const street = all.some((w) => STREET_WORDS.has(w));
  const kind = core.length === 1 && KINDS.has(core[0]) ? core[0] : null;
  const stated = plain(withoutState(text)) !== plain(withoutApartment(text));
  const isCity = !!list?.byName.has(typedText);

  // The last word may be half typed: "stre" is on the way to "st", and the "o" in "museum o" to a word that says nothing.
  const ends = shortFormsOf(last);
  const nothing = !number && core.length > 1 && !STREET_WORDS.has(all[all.length - 2]) && beginsFiller(last);
  /** Whether every wanted word is in the text, each in a word of its own: Avenue B is not on the way to "avenue a". */
  const holds = (inText, wanted) => wanted.every((w, i) => inText.includes(w) || (i === wanted.length - 1 && (
    inText.some((t) => t.startsWith(w) && !wanted.includes(t)) || (w === last && (nothing || ends.some((end) => inText.includes(end))))
  )));
  /** Whether a name begins with a part of the typed text. */
  const begins = (name, start) => name.startsWith(start) || (start.endsWith(last)
    && ends.some((end) => `${name} `.startsWith(`${start.slice(0, start.length - last.length)}${end} `)));

  const scored = found.map((place, i) => {
    const order = place.order ?? i; // where the place search had it
    // "Mesa St" is North Mesa Street and South Mesa Street; La Mesa Street is another one.
    const spare = { street: DIRECTIONS, area: AREA_WORDS, address: road && DIRECTIONS }[place.kind];
    const nameWords = words(place.name).filter((w) => (
      (place.kind === "street" || !isFiller(w)) && (!spare?.has(w) || all.includes(w) || (last.length > 1 && w.startsWith(last)))
    ));
    const nameText = nameWords.join(" ");
    const context = shorten(plain(place.context));
    // The city may be part of the name: "Dallas Love Field", "Houston Zoo", "Texas A&M".
    const own = without(without(nameText, cityShort ?? context), "texas");
    // "Westlake High School" is in Austin, not in Westlake: with the whole name typed, the city in it proves little.
    const whole = nameText === typedText;
    // "Van Zandt-Guinn Elementary" is a school of that name, although Van is a town.
    const kindLeft = nameText.startsWith(`${typedText} `) && nameText.slice(typedText.length + 1).split(" ").every((w) => KINDS.has(w));
    const land = !isCity && last !== "lake" && typedText.length > 4 && nameText.startsWith(typedText) && PUBLIC_LAND.test(nameText.slice(typedText.length));
    // In the country an address has the name of a town some way off.
    const away = split && kmFrom(split.city, place);
    const close = away != null && away < Math.max(place.kind === "address" ? 25 : 12, halfAcross(split.city) + 4);
    // "westlake hig"
    const becomes = !!split?.first && begins(nameText, typedText) && nameText.slice(cityShort.length + 1).split(" ").every((w) => KINDS.has(w));
    const contextWords = context.split(" ");
    // The place's own town at the end, half typed ("memorial park hous") or one that the list lacks ("big bend high school terlingua").
    const towns = [context, contextWords.filter((w) => !isFiller(w)).join(" ")];
    const behind = split && !split.first ? 0 : [1, 2, 3].find((n) => n < typed.length && towns.some((t) => t.startsWith(typed.slice(-n).join(" ")))) ?? 0;
    const before = behind ? typed.slice(0, -behind) : [];
    const beforeText = before.join(" ");
    const allBefore = behind > 0 && [nameText, own].includes(beforeText);
    const clearly = behind > 0 && typed.slice(-behind).join("").length > 2;
    const itself = whole || land || kindLeft || becomes || (allBefore && before.length > 1);
    const there = split ? Math.max(nearCity(context, split.city, list), itself || close ? 0 : -1) : 1;
    const inTown = !!split && there >= 0 && [nameText, own].includes(coreText);
    const extra = nameWords.filter((w) => !cityShort?.split(" ").includes(w)
      && !all.includes(w) && !(last && w.startsWith(last)) && !ends.includes(w));

    // A number is the number of a building or a branch.
    const penalty = extra.reduce((sum, w) => sum + (KINDS.has(w) || contextWords.includes(w) ? 0.7 : /\d/.test(w) ? 4 : 2), 0);
    let score;
    let named = true;
    if (whole || (!DIRECTIONS.has(own) && [nameText, own].some((t) => t === typedText || t === coreText))) score = 92;
    else if (land) score = 94 + penalty;
    else if (kind && holds(nameWords, core)) score = isA(kind, place.name) ? 82 : 68;
    else if ([nameText, own].some((t) => begins(t, typedText))) score = 84;
    else if (allBefore) score = 88;
    else if ([nameText, own].some((t) => begins(t, coreText))) score = 81;
    else if (typed.length === 1 && last.length > 1 && initials(place.name).startsWith(last)) score = 90 + penalty;
    else if (clearly && nameText.startsWith(beforeText)) score = 82;
    else if (holds(nameWords, core) || (clearly && holds(nameWords, before))) score = 74;
    else if (holds([...nameWords, ...contextWords, "tx", "texas"], typed)) score = 64;
    // The rest match by another name of theirs, so the first of them is a good one; but an address has
    // no other name, and a missing "am" is no other name either, only letters found somewhere.
    else {
      named = false;
      score = number || core.some((w) => w.length < 3 && !nameWords.includes(w)) ? 50 : 81 + penalty - order * 2.75;
    }

    score -= penalty + order * 0.25;
    if (["street", "area"].includes(place.kind) && words(place.name).length > nameWords.length) score -= 3; // Main Street before North Main Street
    if (!split && list) score -= 2.5 * obscurity(list.byName.get(context)?.rank ?? 2000); // Congress Avenue is the one in Austin
    if (split) score += itself && there === 0 ? -(split.first ? 2 : 10) : { 1: 5, 0: -6, [-1]: -16 }[there];
    if (place.km != null && !(split && (whole || land))) score -= Math.min(9, place.km / 12);
    // Big places are drawn as a relation of several shapes, or as one shape; shops are often only a point.
    score += { relation: 3, way: 1 }[/:(relation|way)\//.exec(place.id)?.[1]] ?? 0;
    if (place.source === "foursquare") score -= 8;
    if (place.source === "geonames") score -= kind ? 12 : 9; // many are long gone
    if (/[@#(|]| - [NSEW]\b|, (?:The|Old)$/.test(place.name)) score -= 12; // the last are plaques: "Ozona Hotel, Old"
    if (extra.some((w) => SMALL_THINGS.has(w))) score -= 14;
    if (extra.some((w) => LODGING.has(w))) score -= 16;
    if (kind === "airport" && extra.includes("intl")) score += 4;
    if (place.kind === "community") score += whole ? 8 : -30;
    else if (stated && !split && !number) score -= 9; // "Bernie, TX" is a town, if need be a misspelled one
    if (place.kind === "area") score += named ? 3 : -10;
    if (place.kind === "street") score += street && !number ? 12 : -10;
    if (place.kind === "address") score += number && nameWords[0] === number ? 12 : -22;
    else if (number) score -= 14;

    // A street, and a house number that was worked out, must be in the very city that was typed.
    const elsewhere = there < (place.kind === "street" || (place.source === "mixed" && !road) ? 1 : 0);
    // Arlington and Lubbock have parts named "North", which nobody means by "north texas".
    const sure = score > 66 && !elsewhere && (place.kind !== "address" || nameWords[0] === number) && !DIRECTIONS.has(nameText);
    // The same house number in another town, or on another road, is of no use to anyone, nor is a city that the page knows.
    const useless = place.kind === "address" ? (there < 0 && away != null) || (road && !nameWords.includes(road))
      : place.kind === "community" && !!list?.byName.has(shorten(plain(place.name)));
    return { ...place, context: list?.byName.get(context)?.name ?? place.context, order, score, sure, named, whole, complete: whole || inTown || allBefore, useless };
  }).filter((p) => !p.useless);
  // When something has the whole name, what only might be meant comes after it.
  if (scored.some((p) => p.complete)) scored.forEach((p) => { if (!p.named) p.score -= 14; });

  const best = new Map();
  scored.sort((a, b) => b.score - a.score).forEach((p) => {
    const key = `${plain(p.name)}|${p.context}`;
    const kept = best.get(key);
    if (!kept) best.set(key, p);
    // Of several branches in one city the one counts that the place search puts first; but not an old point before what is
    // drawn with its shape, or before a newer record.
    else if (p.order < kept.order && Math.abs(p.km - kept.km) > 3 && p.source !== "geonames" && !DRAWN.test(kept.id)) best.set(key, { ...p, score: kept.score, sure: kept.sure });
  });
  return [...best.values()];
}

/** The page's own finds and the ranked places as one list of at most `most`. */
export function mergePlaces(own, places, most = 7) {
  const fromList = own.slice(0, places.length ? 4 : most);
  const key = (p) => `${words(p.name).filter((w) => !isFiller(w)).join(" ")}|${p.context}`;
  const listed = new Set(fromList.map(key));
  // A neighborhood or a shop with a city's name comes well after the city ("San Antonio" in El Paso). While the name is
  // half typed, so does what begins with it: "galves" is Galveston before it is the Galveston Railroad Museum. And
  // before a big city comes nothing but a whole name: "dal" is Dallas, not Dalworth. The same goes for a county: "tarrant"
  // is no neighborhood in Euless, and "harr" the county of Houston.
  const cities = fromList.filter((c) => c.sure && !c.guess && (["city", "community"].includes(c.kind) || (c.kind === "county" && (c.exact || c.rank < 50))));
  // A campus or a park with exactly the typed name comes before a well-known place that only has the words in its name:
  // Southwestern University is not UT Southwestern. A mere point with that name can be a plaque for what once stood there.
  const whole = places.find((p) => p.whole && p.sure && DRAWN.test(p.id));
  const mine = fromList.map((c) => (whole && c.kind === "place" && !c.whole ? { ...c, score: Math.min(c.score, whole.score - 1) } : c));
  // "El Paso, El Paso" and "El Paso, Anthony" are records of the city itself.
  const again = (p) => p.kind === "place" && cities.some((c) => c.kind !== "county" && c.plain === plain(p.name));
  const others = places.filter((p) => !listed.has(key(p)) && !again(p)).map((p) => {
    const name = plain(p.name);
    const same = cities.find((c) => c.plain === name);
    const begins = !same && cities.find((c) => !c.exact && (name.startsWith(`${c.plain} `) || (c.rank < 150 && !p.whole)));
    if (same) return { ...p, score: Math.min(p.score - 15, same.score - 1) };
    return begins ? { ...p, score: Math.min(p.score, begins.score - 1) } : p;
  });
  return [...mine, ...others].sort((a, b) => b.score - a.score).slice(0, most);
}
