/**
 * How typed words are compared with the names of places: accents, capitals and
 * punctuation don't matter, "St" is "Street", and a word may hold a typo.
 */

/** Lower case, without accents or punctuation. "AT&T" becomes "att", "A and M" becomes "am", "St. John's" becomes "st johns". */
export function plain(text) {
  return text.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase()
    .replace(/\b([a-z]) ?(?:&| and ) ?([a-z])\b/g, "$1$2")
    .replace(/[.'\u2019`\u00b4&]/g, "").replace(/[^a-z0-9]+/g, " ").trim();
}

/** A word list without the names every object has, such as "constructor". */
const table = (entries) => Object.assign(Object.create(null), entries);

// Words that are also written short, and kinds of places in the plural ("parks in
// plano"). All spellings become the short one.
const SHORT = table({
  street: "st", saint: "st", road: "rd", avenue: "ave", av: "ave", boulevard: "blvd", drive: "dr", lane: "ln",
  court: "ct", place: "pl", parkway: "pkwy", highway: "hwy", expressway: "expy", expwy: "expy", freeway: "fwy",
  circle: "cir", trail: "trl", square: "sq", terrace: "ter", interstate: "i", ih: "i",
  north: "n", south: "s", east: "e", west: "w", northeast: "ne", northwest: "nw", southeast: "se", southwest: "sw",
  fort: "ft", mount: "mt", university: "univ", elementary: "elem", international: "intl", national: "natl",
  center: "ctr", centre: "ctr", hospital: "hosp", senior: "sr", junior: "jr",
  airports: "airport", churches: "church", colleges: "college", hospitals: "hosp", lakes: "lake", libraries: "library", malls: "mall",
  museums: "museum", parks: "park", schools: "school", stadiums: "stadium", universities: "univ", zoos: "zoo",
});
export const STREET_WORDS = new Set([
  "st", "rd", "ave", "blvd", "dr", "ln", "ct", "pl", "pkwy", "hwy", "expy", "fwy", "cir", "trl", "sq", "ter", "way", "loop", "fm", "rm", "i",
]);
const short = (word) => SHORT[word] ?? word;
/** One of a kind: "hospitals" becomes "hospital", other words stay. */
export const singular = (text) => text
  .replace(/\b(airport|church|college|hospital|lake|mall|museum|park|school|stadium|zoo)(?:e?s)$/i, "$1")
  .replace(/\b(librar|universit)ies$/i, "$1y");
// A mall or a hospital often has another word for that in its name.
const ALSO = { mall: /\b(?:shops|shopping|galleria|outlets?|cent(?:er|re)|square|plaza|mills|crossing|village|market)\b/i, hospital: /\b(?:medical|clinic|health)\b/i };
/**
 * A search without the kind of place in it: {rest, also}, or null. "Northpark
 * mall dallas" is "northpark dallas", and `also` what its name has to have instead.
 */
export function withoutKind(text) {
  const [all, kind] = /\s+(airport|apartments?|building|center|centre|church|hospital|library|mall|museum|park|plaza|stadium|store|theat(?:er|re)|tower)(?=\s|$)/i.exec(text) ?? [];
  const rest = text.replace(all, "");
  return all && rest.length > 3 ? { rest, also: ALSO[kind.toLowerCase()] ?? /./ } : null;
}
/** The same words with every one that has a short form in that form. */
export const shorten = (plainText) => plainText.split(" ").map(short).join(" ");
/** Whether the last word is one that gets shortened. Then it is complete: "south" is "s", but not the beginning of San Antonio. */
export const endsShortened = (plainText) => {
  const last = plainText.slice(plainText.lastIndexOf(" ") + 1);
  return short(last) !== last;
};
const SHORT_FORMS = new Set(Object.values(SHORT));
/**
 * What a half-typed word may become, in the short form in which names are compared: "stre" is on the way to "st", "nort"
 * to "n", "ne" and "nw". Nothing for a word that is complete.
 */
export const shortFormsOf = (word) => (word.length < 2 || SHORT[word] || SHORT_FORMS.has(word) ? []
  : [...new Set(Object.keys(SHORT).filter((w) => w.startsWith(word)).map(short))]);

/** The words of a text that say something, in their short form. */
const FILLER = new Set(["the", "of", "at", "in", "on", "and", "near", "by", "de", "del", "la", "el", "los", "las", "en", "y"]);
export const DIRECTIONS = new Set(["n", "s", "e", "w", "ne", "nw", "se", "sw"]);
// Roads with a number have many names: "Farm-to-Market Road 3092" is FM 3092, "Ranch Road 620" RM 620, "County Rd 604"
// CR 604, "US-83" and "State Hwy 64" are HWY 83 and HWY 64, and "I-35" is also IH 35.
const ROADS = {
  fm: "farm (?:to )?market(?: road| rd)?|farm (?:road|rd)|f ?m(?: road| rd| hwy)?",
  rm: "ranch (?:to )?market(?: road| rd)?|ranch (?:road|rd)|r ?[mr](?: road| rd)?",
  cr: "(?:county|cnty|co) (?:road|rd)|c ?r",
  hwy: "(?:(?:united states|us|state|st|texas|tx) )?(?:highway|hwy)|us|sh",
  i: "interstate(?: highway| hwy)?|i ?h?",
};
const ROAD_FORMS = Object.entries(ROADS).map(([road, forms]) => [road, new RegExp(`\\b(?:${forms}) ?(?=\\d{1,4}[a-z]?\\b)`, "g")]);
const numberedRoads = (plainText) => ROAD_FORMS.reduce((text, [road, forms]) => text.replace(forms, `${road} `), plainText)
  .replace(/\b(fm|rm|cr|hwy|i) (\d{1,4})([nsew])\b/g, "$1 $2 $3"); // "hwy 146n"
export const words = (text) => numberedRoads(plain(text)).split(" ").filter(Boolean).map(short);

// How the place search may have such a road.
const ROAD_NAMES = {
  fm: ["fm", "farm to market"], rm: ["rm", "ranch road", "ranch to market"], cr: ["cr", "county road"], hwy: ["highway", "hwy"], i: ["interstate", "i"],
};
const ON_NUMBERED = /^(\d+[a-z]?) (?:(?:[nsew]|[ns][ew]|north|south|east|west) )?(fm|rm|cr|hwy|i) (\d{1,4}[a-z]?)(?: (?:[nsew]|[ns][ew]|north|south|east|west)(?= |$))?(?: (?:road|rd)(?= |$))?(.*)$/;
/**
 * An address on a road with a number: that number, and the address in every
 * `way` it may be on record, without directions: "12800 state hwy 64 e tyler" is
 * also "12800 highway 64 tyler". Null for all other texts.
 */
export function onNumberedRoad(text) {
  const [, house, road, number, rest] = ON_NUMBERED.exec(numberedRoads(plain(text))) ?? [];
  return road ? { number, ways: ROAD_NAMES[road].map((way) => `${house} ${way} ${number}${rest}`) } : null;
}
export const isFiller = (word) => FILLER.has(word);
/** "o", on the way to "of" */
export const beginsFiller = (word) => word.length < 3 && [...FILLER].some((w) => w.startsWith(word));

/**
 * How many slips of the finger (a letter added, left out or changed, two
 * swapped) lie between `a` and `b`; `most` + 1 when there are more than `most`.
 * With `begins`, `b` may go on after the part that `a` spells.
 */
export function slips(a, b, most, begins = false) {
  if (a.length - b.length > most || (!begins && b.length - a.length > most)) return most + 1;
  let before = [];
  let row = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const next = [i];
    let least = i;
    for (let j = 1; j <= b.length; j++) {
      let cost = Math.min(row[j] + 1, next[j - 1] + 1, row[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) cost = Math.min(cost, before[j - 2] + 1);
      next.push(cost);
      if (cost < least) least = cost;
    }
    if (least > most) return most + 1;
    before = row;
    row = next;
  }
  return Math.min(most + 1, begins ? Math.min(...row) : row[b.length]);
}

/** How many slips to forgive in a text of this length. */
export const forgiven = (length) => (length < 4 ? 0 : length < 6 ? 1 : length < 10 ? 2 : 3);

// What a search may have around the place itself: "air quality in lubbock today", "near fort worth", "parks near me".
const AIR = "(?:air quality(?: index)?|air pollution|aqi|pm ?2[.,]?5|pollution|smog|(?:wildfire )?smoke|dust storm|haze|ozone|weather|"
  + "calidad del? aire|contaminaci[oó]n(?: del aire)?|ozono|humo)";
const NOW = "(?:\\s+(?:right now|now|today|tonight|map|levels?|alerts?|report|forecast|hoy|ahora|mapa|alertas?|pron[oó]stico))";
// "What's the air quality in Waco?"
const ASKING = "(?:(?:what|how|is|are|the|what['\u2019]?s|how['\u2019]?s|today['\u2019]?s|current|live|local|cu[aá]l|c[oó]mo|es|est[aá]|la)\\s+)*";
const NEAR_ME = /\s+(?:near me|nearby|cerca de m[ií])$/i;
const AIR_FIRST = new RegExp(`^${ASKING}${AIR}${NOW}?(?:\\s+(?:in|at|near|around|for|en|de))?(?:\\s+the)?\\s+`, "i"); // but "in De Leon"
const AIR_LAST = new RegExp(`(?:\\s+(?:the|la))?\\s+${AIR}${NOW}?$`, "i");
const NOWHERE = new RegExp(`^(?:(?:near )?me|near|here|nearby|(?:my|current) location|cerca de m[ií]|aqu[ií]|mi ubicaci[oó]n|${ASKING}${AIR}${NOW}?)?$`, "i");
/** A search without what the whole map is about, or "" when it names no place: "near me", "air quality". */
export function withoutTopic(text) {
  let rest = text.replace(/[\s?!.]+$/, "").trim().replace(NEAR_ME, "");
  if (AIR_FIRST.test(rest)) rest = rest.replace(AIR_FIRST, "").replace(new RegExp(`${NOW}$`, "i"), "");
  rest = rest.replace(AIR_LAST, "").trim();
  return NOWHERE.test(rest) ? "" : rest;
}
/** The place that is asked about, also without a "near" or "in" before it. */
export const placeIn = (text) => withoutTopic(text).replace(/^(?:near|close to|around|in|cerca de|en)\s+/i, "");
/** Whether what is near the visitor was asked for, wherever that is. */
export const asksNearMe = (text) => NEAR_ME.test(text);

// Spanish words in the name of a place that the map data has in English.
const PHRASES = [
  [/\bisla (?:del )?padre\b/g, "south padre island"], [/\bbellas artes\b/g, "fine arts"],
  [/\bcentro comercial\b/g, "mall"], [/\bcentro medico\b/g, "medical center"], [/\bcentro de convenciones\b/g, "convention center"],
  [/\bcentro comunitario\b/g, "community center"], [/\bcentro de salud\b/g, "health center"], [/\boficina de correos?\b/g, "post office"],
  [/\bescuela (primaria|secundaria|preparatoria)\b/g, "$1"], [/\bparque estatal\b/g, "state park"],
];
const IN_ENGLISH = table({
  aeropuerto: "airport", acuario: "aquarium", arte: "art", alcaldia: "city hall", ayuntamiento: "city hall", biblioteca: "library", calle: "street",
  carretera: "highway", centro: "downtown", ciencia: "science", ciudad: "city", clinica: "clinic", colegio: "school", correo: "post office", correos: "post office",
  escuela: "school", estacion: "station", estadio: "stadium", historia: "history", iglesia: "church", infantil: "children's", isla: "island", jardin: "garden",
  juzgado: "courthouse", lago: "lake", metodista: "methodist", mision: "mission", museo: "museum", naturales: "natural", nino: "children's", palacio: "palace",
  parque: "park", playa: "beach", preparatoria: "high school", primaria: "elementary school", puente: "bridge", puerto: "port", refineria: "refinery",
  rio: "river", secundaria: "middle school", teatro: "theater", tribunal: "courthouse", universidad: "university", zoologico: "zoo",
});
// These are only found with their signs.
const SIGNS = table({ att: "at&t", bucees: "buc-ee's", buccees: "buc-ee's" });
const english = (word) => IN_ENGLISH[word] ?? IN_ENGLISH[word.replace(/e?s$/, "")] ?? IN_ENGLISH[word.replace(/s$/, "")];
const ARTICLES = new Set(["el", "la", "los", "las"]);
/**
 * The search with its Spanish words in English, or null when it has none.
 * `names`: the beginnings of city names with an article, which keep it ("el paso").
 */
export function inEnglish(text, names = new Set()) {
  const asTyped = plain(text);
  const typed = PHRASES.reduce((rest, [phrase, meaning]) => rest.replace(phrase, meaning), asTyped).split(" ");
  if (typed.join(" ") === asTyped && !typed.some(english)) return null;
  return typed.filter((word, i) => !["de", "del", "en", "y"].includes(word) && !(ARTICLES.has(word) && !names.has(`${word} ${typed[i + 1]}`)))
    .map((word) => english(word) ?? SIGNS[word] ?? word).join(" ");
}

// The place search does not know these short forms.
const KIND_IN_FULL = table({
  hs: "high school", ms: "middle school", jh: "junior high", elem: "elementary", univ: "university", hosp: "hospital", ctr: "center", intl: "international",
});
// "Houston Zoo, 6200 Hermann Park Dr, Houston, TX 77030", the way other maps share a place.
const NAME_BEFORE_ADDRESS = /^[^\d,][^,]*,\s*(?=\d+[a-z]?\s+[^\s,\d])/i;
const HALF_ZIP = /([\s,](?:tx|texas)\.?|,)[\s,]*\d{1,4}$/i; // "1500 Marilla St, Dallas, TX 752"
/**
 * What is looked up for a typed text: without what the map is about, without a
 * name in front of an address or a half-typed ZIP code behind it, and with short
 * forms written out: "bellaire hs" is Bellaire High School, but "HS Green" is a name.
 */
export const lookedUp = (text) => withoutTopic(text.replace(/\s+/g, " ")).replace(NAME_BEFORE_ADDRESS, "").replace(HALF_ZIP, (_, state) => (state === "," ? "" : state)).split(" ")
  .map((word, i) => ((i || word.length > 2) && KIND_IN_FULL[word.toLowerCase().replace(/[.,]$/, "")]) || word).join(" ")
  .replace(/\bfine art\b/i, "fine arts");

// What people call things, for repairing a search that found nothing: "huston zo", "universty of houston".
const COMMON = (
  "airport arboretum arena art arts auditorium ballpark baptist beach boardwalk botanical bridge building campus cathedral catholic cemetery center "
  + "central children childrens church city clinic coliseum college community convention country courthouse creek district downtown "
  + "elementary executive fairgrounds federal field fire forest fort galleria garden gardens general golf hall harbor health heights "
  + "high highland hills historic history hospital hotel house international island junior lake lakes library mall marina market "
  + "medical memorial methodist middle midtown mission monument museum national nature north oaks observatory office outlets park pier place plaza police post "
  + "presbyterian preserve public ranch recreation refinery regional river road saint school science senior shopping south space speedway "
  + "springs square stadium state station street technology terminal theater theatre tower town trail uptown university "
  + "valley veterans village west world zoo"
).split(" ");
const FAMILIAR = new Set([...COMMON, ...Object.keys(SHORT), ...Object.keys(IN_ENGLISH)]);

/**
 * The search with misspelled words repaired, or null when there is nothing to
 * repair. `names`: words of the names of cities and well-known places, best known
 * first. A word is only bent to one of them when `boldly`: "dallas love feild"
 * has one mistake, although Live Oak is a city. `right`: words to leave alone.
 */
export function respell(text, names = [], boldly = false, right = new Set()) {
  const known = new Set(names);
  const typed = plain(text);
  const fixed = typed.split(" ").map((word) => {
    if (SIGNS[word]) return SIGNS[word];
    if (word.length < 4 || /\d/.test(word) || right.has(word) || [word, word.replace(/s$/, "")].some((w) => known.has(w) || FAMILIAR.has(w))) return word;
    const most = forgiven(word.length) - (word.length > 5 ? 1 : 0);
    let best = null;
    let least = most + 1;
    for (const list of boldly ? [names, COMMON] : [COMMON]) {
      for (const candidate of list) {
        const n = slips(word, candidate, Math.min(most, least), false) + (candidate[0] === word[0] ? 0 : 0.5);
        if (n < least) { least = n; best = candidate; }
      }
    }
    return best ?? word;
  }).join(" ");
  return fixed !== typed ? fixed : null;
}
