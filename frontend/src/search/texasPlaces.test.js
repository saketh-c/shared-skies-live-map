import { describe, expect, it } from "vitest";
import { list } from "./sample.js";
import { areaOf, cityIn, findPlaces, prepare, withoutState } from "./texasPlaces.js";

const names = (text) => findPlaces(text, list).map((p) => `${p.name} (${p.kind})`);
const first = (text) => findPlaces(text, list)[0];

describe("prepare", () => {
  it("turns the sides of a place into its bounds", () => {
    const [w, s, e, n] = first("Plano").bounds;
    [[w, -96.86], [s, 32.98], [e, -96.62], [n, 33.12]].forEach(([side, at]) => expect(side).toBeCloseTo(at, 6));
  });
});

describe("findPlaces", () => {
  it.each([
    ["Dallas", "Dallas (city)"], ["dallas, tx", "Dallas (city)"], ["Dallas Texas USA", "Dallas (city)"], ["dal", "Dallas (city)"],
    ["ft worth", "Fort Worth (city)"], ["Fort W", "Fort Worth (city)"], ["mc kinney", "McKinney (city)"], ["elpaso", "El Paso (city)"],
    ["dallas county", "Dallas (county)"], ["Condado de Harris", "Harris (county)"], ["Harris Co", "Harris (county)"], ["houston county", "Houston (county)"],
    ["75201", "75201 (zip)"], ["75201-1234", "75201 (zip)"], ["zip code 75201", "75201 (zip)"], ["código postal 75201", "75201 (zip)"],
    ["Plano 75024", "75024 (zip)"], ["Plano, TX 75024", "75024 (zip)"], ["75024 plano", "75024 (zip)"], ["TX 75201", "75201 (zip)"], ["75201, Texas", "75201 (zip)"],
    ["west dallas", "West Dallas (community)"],
  ])("%s is %s, without asking", (text, expected) => {
    expect(names(text)[0]).toBe(expected);
    expect(first(text).sure).toBe(true);
  });
  it.each([
    ["dalas", "Dallas (city)"], ["dallsa", "Dallas (city)"], ["huston", "Houston (city)"], ["corpus cristi", "Corpus Christi (city)"],
    ["san antonoi", "San Antonio (city)"], ["mckiney", "McKinney (city)"], ["richardsen", "Richardson (city)"], ["colin county", "Collin (county)"],
  ])("forgives %s for %s", (text, expected) => {
    expect(names(text)[0]).toBe(expected);
    expect(first(text)).toMatchObject({ sure: true, guess: true });
  });
  it("tells the whole name from the beginning of one", () => {
    expect(["Dallas", "dalhart, tx", "Dallas County", "75201", "Plano 75024"].map((text) => first(text).exact)).toEqual([true, true, true, true, true]);
    expect(["Dalla", "corpus", "dalas"].map((text) => !!first(text).exact)).toEqual([false, false, false]);
  });
  it("takes a name with the state behind it for a city, however it is spelled", () => {
    expect(first("rchrdsn")).toBeUndefined();
    expect(first("Rchrdsn, TX")).toMatchObject({ name: "Richardson", sure: true });
    expect(first("Richerd, TX")).toBeUndefined(); // the whole name, though
  });
  it("is nearly certain of a long name with one slip in it", () => {
    expect(first("richardsn").score).toBeGreaterThan(85);
    expect(first("richrdsn").score).toBeLessThan(80);
  });
  it("knows South Padre Island as Padre Island", () => {
    const [padre] = [["South Padre Island", 0, 0, 26.1, -97.2, -1, -1, 1, 1]];
    const island = prepare({ counties: [["Cameron", 26.1, -97.5, -1, -1, 1, 1]], cities: [padre], zips: [] });
    for (const text of ["padre island", "south padre"]) expect(findPlaces(text, island), text).toMatchObject([{ name: "South Padre Island", sure: true }]);
  });
  it("puts the bigger place first where both fit", () => {
    expect(names("mc")).toEqual(["McKinney (city)", "McAllen (city)"]);
    expect(names("hous")).toEqual(["Houston (city)", "Houston (county)"]);
  });
  it("does not take a whole word for the first letter of a name", () => {
    expect(names("south")).toEqual([]); // "s" for short, like San Antonio
    expect(names("fort")).toEqual(["Fort Worth (city)"]);
    expect(names("west")).toEqual(["West Dallas (community)"]);
  });
  it("keeps the county while its name is being finished, and puts it first in the end", () => {
    for (const text of ["dallas c", "dallas co", "dallas cou", "dallas count", "dallas county"]) expect(names(text), text).toContain("Dallas (county)");
    expect(findPlaces("tarrant county", list)[0]).toMatchObject({ name: "Tarrant", exact: true });
    expect(findPlaces("tarrant county", list)[0].score).toBeGreaterThan(98); // before Tarrant County College
    expect(findPlaces("tarrant count", list)[0]).toMatchObject({ name: "Tarrant", exact: false });
  });
  it("lists the ZIP codes of a city while one is typed", () => {
    for (const text of ["Austin, TX 787", "austin 7"]) expect(names(text), text).toEqual(["Austin (city)", "78701 (zip)"]);
    expect(names("austin 76")).toEqual(["Austin (city)"]);
    for (const text of ["highway 6", "austin 9", "dallas 635"]) expect(names(text), text).toEqual([]); // no ZIP code of Texas
  });
  it("keeps the place while its state is typed", () => {
    for (const text of ["Austin, T", "austin, te", "austin, tex", "austin texa", "austin, texas"]) expect(findPlaces(text, list)[0], text).toMatchObject({ name: "Austin", exact: true });
    expect(names("collin county, tex")[0]).toBe("Collin (county)");
  });
  it("knows a town without its \"The\"", () => {
    const woods = prepare({ counties: [["Montgomery", 30.3, -95.5, -1, -1, 1, 1]], cities: [["The Woodlands", 0, 1, 30.17, -95.5, -1, -1, 1, 1]], zips: [] });
    for (const text of ["woodlands", "Woodlands, TX", "the woodlands"]) expect(findPlaces(text, woods)[0], text).toMatchObject({ name: "The Woodlands", exact: true });
  });
  it("takes Loop 610 and Spur 97 for roads, although there are towns with these names", () => {
    const towns = prepare({ counties: [["Gaines", 32.7, -102.6, -1, -1, 1, 1]], cities: [["Loop", 0, 1, 32.9, -102.4, -1, -1, 1, 1], ["Spur", 0, 0, 33.5, -100.9, -1, -1, 1, 1]], zips: [["79342", 0, 0, 32.9, -102.4, -1, -1, 1, 1]] });
    for (const text of ["loop 610", "loop 7", "spur 97"]) expect(findPlaces(text, towns), text).toEqual([]);
    expect(findPlaces("loop tx", towns)[0]).toMatchObject({ name: "Loop", exact: true });
    expect(findPlaces("loop 79342", towns)[0]).toMatchObject({ name: "79342", exact: true });
  });
  it("lists ZIP codes that begin like the digits typed so far, and picks none of them", () => {
    expect(names("7502")).toEqual(["75024 (zip)"]);
    expect(findPlaces("750", list).map((p) => p.sure)).toEqual([false, false]);
    expect(names("75")).toEqual([]);
  });
  it("finds nothing in an address, an unknown ZIP code or empty text", () => {
    for (const text of ["", " ", "1500 Marilla St", "99999", "x", "500 dallas", "a&m", "D&A"]) expect(findPlaces(text, list), text).toEqual([]);
  });
});

describe("cityIn", () => {
  it.each([
    ["houston zoo", "Houston", "zoo"], ["zoo in Fort Worth", "Fort Worth", "zoo"], ["AT&T store, Plano, TX", "Plano", "AT&T store"],
    ["1500 Marilla St Dallas", "Dallas", "1500 Marilla St"], ["Texas A&M University College Station", "College Station", "Texas A&M University"],
    ["library ft worth", "Fort Worth", "library"], ["zoo fortworth", "Fort Worth", "zoo"], ["1500 Marilla St, Dallas, TX 75201", "Dallas", "1500 Marilla St"],
    ["1500 Marilla St Apt 5B, Dallas, Texas 75201-1234, USA", "Dallas", "1500 Marilla St"], ["901 K Ave, 75074", "Plano", "901 K Ave"],
  ])("%s: %s, and %s", (text, city, thing) => expect(cityIn(text, list)).toMatchObject({ city: { name: city }, thing }));
  it("takes the longest name of a town at the end", () => {
    expect(cityIn("library west dallas", list)).toMatchObject({ city: { name: "West Dallas" }, thing: "library" });
    expect(cityIn("1500 main st west dallas", list)).toMatchObject({ city: { name: "West Dallas" } });
  });
  it("prefers a better known city at the end to a small one at the beginning", () => {
    const [rivers, houston] = ["River Oaks", "Houston"].map((name) => [name, 0, 0, 30, -96, -1, -1, 1, 1]);
    const two = prepare({ counties: [["Harris", 30, -96, -1, -1, 1, 1]], cities: [houston, rivers], zips: [] });
    expect(cityIn("river oaks houston", two)).toMatchObject({ city: { name: "Houston" }, thing: "river oaks" });
  });
  it("is null without a city, or with nothing else", () => {
    for (const text of ["zoo", "Dallas", "Dallas, TX", "the Dallas", "500 Highland Park", ""]) expect(cityIn(text, list), text).toBeNull();
  });
  it("says whether the city comes first", () => {
    expect(["austin college", "zoo in austin"].map((text) => cityIn(text, list).first)).toEqual([true, false]);
  });
});

it.each([
  ["609 Hwy 44, Dallas, TX 75201", "75201"], ["609 Hwy 44 Dallas 75201-1234", "75201"], ["609 Hwy 44 Dallas", "Dallas"], ["qwxzv school plano", "Plano"], ["609 Hwy 44", undefined],
])("areaOf: %s is in %s", (text, expected) => expect(areaOf(text, list)?.name).toBe(expected));

it.each([
  ["Plano, Texas", "Plano"], ["Texas State University", "Texas State University"], ["1500 Marilla St, Dallas, TX 75201", "1500 Marilla St, Dallas"],
  ["1100 Congress Ave #204, Austin, TX 78701, USA", "1100 Congress Ave, Austin"], ["1100 Congress Ave Suite 204", "1100 Congress Ave"],
  ["13450 RM 620, Austin, TX", "13450 RM 620, Austin"], ["Unit 3 Cafe", "Unit 3 Cafe"], ["75201", "75201"], ["Texas", "Texas"], ["TX 75201", "TX"],
])("withoutState: %s is %s", (text, expected) => expect(withoutState(text)).toBe(expected));
