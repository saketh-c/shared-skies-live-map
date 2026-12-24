/**
 * Cities near Texas and the biggest ones farther away. Whoever types one of
 * them learns that the map ends at the state line, instead of being taken to
 * New Orleans Street on the Bolivar Peninsula.
 */
import { plain, shorten } from "./words.js";

const CITIES = {
  Oklahoma: ["Broken Arrow", "Edmond", "Lawton", "Norman", "Oklahoma City", "Stillwater", "Tulsa"],
  Louisiana: ["Alexandria", "Baton Rouge", "Bossier City", "Lafayette", "Lake Charles", "New Orleans", "Shreveport"],
  "New Mexico": ["Albuquerque", "Carlsbad", "Clovis", "Hobbs", "Las Cruces", "Roswell", "Santa Fe"],
  Arkansas: ["Bentonville", "Fayetteville", "Fort Smith", "Hot Springs", "Little Rock"],
  Arizona: ["Mesa", "Phoenix", "Scottsdale", "Tucson"],
  California: ["Fresno", "Long Beach", "Los Angeles", "Oakland", "Sacramento", "San Diego", "San Francisco", "San Jose"],
  Colorado: ["Aurora", "Boulder", "Colorado Springs", "Denver"],
  Florida: ["Jacksonville", "Miami", "Orlando", "Tallahassee", "Tampa"],
  Georgia: ["Atlanta", "Savannah"],
  Illinois: ["Chicago"],
  Indiana: ["Indianapolis"],
  Kansas: ["Topeka", "Wichita"],
  Kentucky: ["Lexington", "Louisville"],
  Maryland: ["Baltimore"],
  Massachusetts: ["Boston"],
  Michigan: ["Detroit"],
  Minnesota: ["Minneapolis", "Saint Paul"],
  Mississippi: ["Biloxi", "Jackson"],
  Missouri: ["Kansas City", "Saint Louis"],
  Nebraska: ["Lincoln", "Omaha"],
  Nevada: ["Las Vegas", "Reno"],
  "New York": ["Brooklyn", "Buffalo", "New York", "New York City"],
  "North Carolina": ["Charlotte", "Raleigh"],
  Ohio: ["Cincinnati", "Cleveland", "Columbus"],
  Oregon: ["Portland"],
  Pennsylvania: ["Philadelphia", "Pittsburgh"],
  Tennessee: ["Knoxville", "Memphis", "Nashville"],
  Utah: ["Salt Lake City"],
  Virginia: ["Richmond", "Virginia Beach"],
  Washington: ["Seattle", "Spokane"],
  "Washington, D.C.": ["Washington DC"],
  Wisconsin: ["Madison", "Milwaukee"],
  Alabama: ["Birmingham", "Montgomery"],
  Hawaii: ["Honolulu"],
  Mexico: ["Ciudad Acuña", "Ciudad Juárez", "Juárez", "Matamoros", "Mexico City", "Monterrey", "Nuevo Laredo", "Piedras Negras", "Reynosa"],
};
const CODES = {
  ok: "Oklahoma", la: "Louisiana", nm: "New Mexico", ar: "Arkansas", az: "Arizona", ca: "California", co: "Colorado", fl: "Florida",
  ga: "Georgia", il: "Illinois", in: "Indiana", ks: "Kansas", ky: "Kentucky", md: "Maryland", ma: "Massachusetts", mi: "Michigan",
  mn: "Minnesota", ms: "Mississippi", mo: "Missouri", ne: "Nebraska", nv: "Nevada", ny: "New York", nc: "North Carolina", oh: "Ohio",
  or: "Oregon", pa: "Pennsylvania", tn: "Tennessee", ut: "Utah", va: "Virginia", wa: "Washington", wi: "Wisconsin", al: "Alabama",
  hi: "Hawaii", mx: "Mexico",
};

const key = (text) => shorten(plain(text)); // "St Louis" is Saint Louis
const byName = new Map();
for (const [state, names] of Object.entries(CITIES)) {
  const code = Object.keys(CODES).find((c) => CODES[c] === state);
  for (const name of names) {
    const city = { kind: "elsewhere", name, context: state, outside: true, score: 100, sure: true };
    byName.set(key(name), { ...city, alone: true });
    for (const suffix of [state, code].filter(Boolean)) byName.set(key(`${name} ${suffix}`), city);
  }
}

/**
 * The city outside Texas that a text names, as a result that says so, or null.
 * `inTexas`: whether Texas has a city of that name, too ("Atlanta", "Santa Fe");
 * then only the name with its state means the other one ("santa fe nm").
 */
export function cityElsewhere(text, inTexas = false) {
  const { alone, ...city } = byName.get(key(text.replace(/,?\s*(?:usa?|united states|m[eé]xico)$/i, ""))) ?? byName.get(key(text)) ?? {};
  return city.name && !(alone && inTexas) ? city : null;
}
