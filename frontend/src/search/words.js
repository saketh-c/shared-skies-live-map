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

// Words that are also written short, and kinds of places in the plural ("parks in
// plano"). All spellings become the short one.
const SHORT = {
  street: "st", saint: "st", road: "rd", avenue: "ave", av: "ave", boulevard: "blvd", drive: "dr", lane: "ln",
  court: "ct", place: "pl", parkway: "pkwy", highway: "hwy", expressway: "expy", expwy: "expy", freeway: "fwy",
  circle: "cir", trail: "trl", square: "sq", terrace: "ter", interstate: "i", ih: "i",
  north: "n", south: "s", east: "e", west: "w", northeast: "ne", northwest: "nw", southeast: "se", southwest: "sw",
  fort: "ft", mount: "mt", university: "univ", elementary: "elem", international: "intl", intercontinental: "intl", national: "natl",
  center: "ctr", centre: "ctr", hospital: "hosp", senior: "sr", junior: "jr",
  airports: "airport", churches: "church", colleges: "college", hospitals: "hosp", lakes: "lake", libraries: "library", malls: "mall",
  museums: "museum", parks: "park", schools: "school", stadiums: "stadium", universities: "univ", zoos: "zoo",
};
export const STREET_WORDS = new Set([
  "st", "rd", "ave", "blvd", "dr", "ln", "ct", "pl", "pkwy", "hwy", "expy", "fwy", "cir", "trl", "sq", "ter", "way", "loop", "fm", "i",
]);
const short = (word) => SHORT[word] ?? word;
/** One of a kind: "hospitals" becomes "hospital", other words stay. */
export const singular = (text) => text
  .replace(/\b(airport|church|college|hospital|lake|mall|museum|park|school|stadium|zoo)(?:e?s)$/i, "$1")
  .replace(/\b(librar|universit)ies$/i, "$1y");
/** The same words with every one that has a short form in that form. */
export const shorten = (plainText) => plainText.split(" ").map(short).join(" ");

/** The words of a text that say something, in their short form. */
const FILLER = new Set(["the", "of", "at", "in", "on", "and", "near", "by", "de", "del", "la", "el", "los", "las", "en", "y"]);
export const words = (text) => plain(text).split(" ").filter(Boolean).map(short);
export const isFiller = (word) => FILLER.has(word);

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

// What people call things, for repairing a search that found nothing: "huston
// zo", "universty of houston". City names join them once the list is loaded.
const COMMON = (
  "airport arboretum arena art arts auditorium baptist beach botanical bridge building campus catholic cemetery center "
  + "central children church city clinic coliseum college community convention country courthouse creek district downtown "
  + "elementary executive fairgrounds federal field fire forest fort garden gardens general golf hall health heights "
  + "high highland hills historic history hospital hotel house international island junior lake lakes library mall market "
  + "medical memorial methodist middle midtown mission museum national nature north oaks office park place plaza police post "
  + "presbyterian preserve public ranch recreation regional river road saint school science senior shopping south space "
  + "springs square stadium state station street technology terminal theater theatre tower town trail uptown university "
  + "valley veterans village west zoo"
).split(" ");

// Spanish words in the name of a place that the map data has in English.
const IN_ENGLISH = {
  aeropuerto: "airport", acuario: "aquarium", biblioteca: "library", calle: "street", carretera: "highway", centro: "downtown",
  ciudad: "city", colegio: "school", correo: "post office", correos: "post office", escuela: "school", estacion: "station",
  estadio: "stadium", iglesia: "church", isla: "island", jardin: "garden", juzgado: "courthouse", lago: "lake", museo: "museum",
  palacio: "palace", parque: "park", playa: "beach", preparatoria: "high school", primaria: "elementary school", puente: "bridge",
  rio: "river", secundaria: "middle school", tribunal: "courthouse", universidad: "university", zoologico: "zoo",
};
// Written without its sign, the place search does not find it.
const WITH_SIGN = { att: "at&t" };
const SPANISH_FILLER = new Set(["de", "del", "la", "las", "los", "el", "en", "y"]);

/**
 * The same search with Spanish words in English and misspelled words repaired,
 * or null when there is nothing to change. `names`: words of city names, best
 * known first.
 */
export function repair(text, names = []) {
  const typed = plain(text).split(" ").filter(Boolean);
  const english = (word) => IN_ENGLISH[word] ?? IN_ENGLISH[word.replace(/e?s$/, "")] ?? IN_ENGLISH[word.replace(/s$/, "")];
  const spanish = typed.some(english);
  const known = new Set([...COMMON, ...names]);
  const fixed = typed.filter((word) => !(spanish && SPANISH_FILLER.has(word))).map((word) => {
    if (english(word) ?? WITH_SIGN[word]) return english(word) ?? WITH_SIGN[word];
    if (word.length < 4 || known.has(word) || SHORT[word] || /\d/.test(word)) return word;
    const most = forgiven(word.length) - (word.length > 5 ? 1 : 0);
    let best = null;
    let least = most + 1;
    for (const list of [names, COMMON]) {
      for (const candidate of list) {
        const n = slips(word, candidate, Math.min(most, least), false) + (candidate[0] === word[0] ? 0 : 0.5);
        if (n < least) { least = n; best = candidate; }
      }
    }
    return best ?? word;
  });
  const result = fixed.join(" ");
  return result && result !== typed.join(" ") ? result : null;
}
