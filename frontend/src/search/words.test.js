import { describe, expect, it } from "vitest";
import { endsShortened, inEnglish, lookedUp, onNumberedRoad, placeIn, plain, respell, shorten, shortFormsOf, slips, withoutKind, words } from "./words.js";

describe("plain", () => {
  it.each([
    ["  Peña  Station ", "pena station"],
    ["St. John's", "st johns"],
    ["Dallas/Fort Worth", "dallas fort worth"],
    ["AT&T Stadium", "att stadium"],
    ["Texas A&M", "texas am"],
    ["Texas A and M", "texas am"],
    ["Texas A & M", "texas am"],
    ["Arts and Letters", "arts and letters"],
  ])("%s is %s", (text, expected) => expect(plain(text)).toBe(expected));
});

it("shorten writes both spellings of a word the same way", () => {
  expect(shorten("fort worth")).toBe(shorten("ft worth"));
  expect(shorten("1500 north main street")).toBe("1500 n main st");
});

it.each([
  ["600 South Farm-to-Market Road 3092", "600 s fm 3092"], ["Farm to Market 1960", "fm 1960"], ["fm1103", "fm 1103"], ["Farm Rd 1847", "fm 1847"],
  ["Ranch Road 620 North", "rm 620 n"], ["RR 620", "rm 620"], ["Ranch-to-Market Road 2222", "rm 2222"], ["King Ranch Road", "king ranch rd"],
  ["County Rd 604", "cr 604"], ["cr604", "cr 604"], ["State Highway 64 East", "hwy 64 e"], ["U.S. 83", "hwy 83"], ["United States Highway 83", "hwy 83"],
  ["St Hwy 146N", "hwy 146 n"], ["Interstate 35", "i 35"], ["IH-35", "i 35"], ["I35", "i 35"], ["Us and Them", "us and them"], ["TX 75201", "tx 75201"],
])("words: %s is %s", (text, expected) => expect(words(text).join(" ")).toBe(expected));

it.each([
  ["2380 fm 812 dale", ["2380 fm 812 dale", "2380 farm to market 812 dale"]], ["12800 state hwy 64 e tyler", ["12800 highway 64 tyler", "12800 hwy 64 tyler"]],
  ["777 S I-35 E Red Oak", ["777 interstate 35 red oak", "777 i 35 red oak"]], ["510 County Road 348", ["510 cr 348", "510 county road 348"]],
])("onNumberedRoad: %s", (text, ways) => expect(onNumberedRoad(text).ways).toEqual(ways));
it("onNumberedRoad is null for other addresses", () => {
  for (const text of ["1500 marilla st", "fm 812", "100 main st", "houston zoo", ""]) expect(onNumberedRoad(text), text).toBeNull();
});

it.each([
  ["air quality in Lubbock", "Lubbock"], ["Houston AQI", "Houston"], ["near Fort Worth", "Fort Worth"], ["parks near me", "parks"],
  ["calidad del aire en Laredo", "Laredo"], ["PM2.5 Dallas", "Dallas"], ["Weatherford", "Weatherford"], ["Inwood", "Inwood"],
  ["Austin air quality today", "Austin"], ["air quality index Waco today", "Waco"], ["houston smog", "houston"], ["ozone San Antonio", "San Antonio"], ["Ozona", "Ozona"],
  ["air quality near me", ""], ["aqi", ""], ["near me", ""], ["my location", ""], ["", ""],
])("placeIn: %s is about %s", (text, expected) => expect(placeIn(text)).toBe(expected));

it.each([
  ["bellaire hs", "bellaire high school"], ["Hogg MS Houston", "Hogg middle school Houston"], ["peet jh conroe", "peet junior high conroe"], ["HS Green", "HS Green"],
  ["univ of houston", "university of houston"], ["museum of fine art houston", "museum of fine arts houston"], ["AQI Houston Zoo", "Houston Zoo"],
  ["Houston Zoo, 6200 Hermann Park Dr, Houston, TX 77030", "6200 Hermann Park Dr, Houston, TX 77030"], ["Plano, TX 75024", "Plano, TX 75024"], ["constructor", "constructor"],
])("lookedUp: %s is looked up as %s", (text, expected) => expect(lookedUp(text)).toBe(expected));

it("withoutKind takes the kind of place out, and says what else a mall is called", () => {
  expect(withoutKind("northpark mall dallas").rest).toBe("northpark dallas");
  expect(["NorthPark Center", "The Shops at La Cantera", "Northpark Drive"].map((name) => withoutKind("northpark mall").also.test(name))).toEqual([true, true, false]);
  for (const text of ["dallas zoo", "the mall", "park"]) expect(withoutKind(text), text).toBeNull();
});

it.each([
  ["stre", ["st"]], ["nort", ["n", "ne", "nw"]], ["univers", ["univ"]], ["boul", ["blvd"]], ["st", []], ["street", []], ["park", []], ["zoo", []], ["x", []], ["constructor", []],
])("shortFormsOf: %s", (word, expected) => expect(shortFormsOf(word)).toEqual(expected));
it.each([["south", true], ["1500 marilla street", true], ["1500 marilla st", false], ["s", false], ["dallas", false]])("endsShortened: %s, %s", (text, expected) => (
  expect(endsShortened(text)).toBe(expected)
));

describe("slips", () => {
  it.each([
    ["dallas", "dallas", 0], ["dalas", "dallas", 1], ["dalals", "dallas", 1], ["huston", "houston", 1], ["elpaso", "el paso", 1],
  ])("%s for %s: %i", (a, b, n) => expect(slips(a, b, 3)).toBe(n));
  it("gives up above the most that is allowed", () => expect(slips("austin", "houston", 1)).toBe(2));
  it("lets the name go on after what was typed", () => {
    expect(slips("corpus cri", "corpus christi", 1, true)).toBe(1);
    expect(slips("corpus cri", "corpus christi", 1)).toBe(2);
  });
});

describe("respell", () => {
  const names = ["houston", "dallas", "corpus", "christi", "worth", "baylor", "live"];
  it.each([
    ["dallas love feild", "dallas love field"], ["parkland hosptial", "parkland hospital"], ["baylor univeristy", "baylor university"], ["childrens muesum houston", "childrens museum houston"],
    ["san jacinto monumnet", "san jacinto monument"], ["att stadium", "at&t stadium"], ["buccees dallas", "buc-ee's dallas"], ["museo de arte de dallsa", null], ["huston zoo", null],
  ])("%s becomes %s", (text, expected) => expect(respell(text, names)).toBe(expected));
  it("leaves the names of towns alone", () => {
    expect(respell("buna library", ["buda"], true)).toBe("buda library");
    expect(respell("buna library", ["buda"], true, new Set(["buna"]))).toBe(null);
  });
  it.each([
    ["huston zoo", "houston zoo"], ["corpus cristi", "corpus christi"], ["museo de arte de dallsa", "museo de arte de dallas"], ["dallas love feild", "dallas live field"],
    ["dallas zoo", null], ["1500 marilla st", null], ["qwxzv", null], ["constructor", null],
  ])("boldly: %s becomes %s", (text, expected) => expect(respell(text, names, true)).toBe(expected));
});

it.each([
  ["aeropuerto de dallas", "airport dallas"], ["Zoológico de Houston", "zoo houston"], ["parques en dallas", "park dallas"], ["isla del padre", "south padre island"],
  ["centro comercial en dallas", "mall dallas"], ["ayuntamiento de houston", "city hall houston"], ["centro de dallas", "downtown dallas"],
  ["museo de ciencias naturales", "museum science natural"], ["museo de bellas artes", "museum fine arts"], ["hospital de niños", "hospital children's"],
  ["museo de arte de El Paso", "museum art el paso"], ["estadio de los cowboys", "stadium cowboys"], ["estadio at&t", "stadium at&t"],
  ["dallas zoo", null], ["la porte", null], ["constructor", null],
])("inEnglish: %s is %s", (text, expected) => expect(inEnglish(text, new Set(["el paso", "la porte"]))).toBe(expected));
