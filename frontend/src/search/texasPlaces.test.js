import { describe, expect, it } from "vitest";
import { list } from "./sample.js";
import { cityIn, findPlaces, prepare, withoutState } from "./texasPlaces.js";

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
  it("puts the bigger place first where both fit", () => {
    expect(names("mc")).toEqual(["McKinney (city)", "McAllen (city)"]);
    expect(names("hous")).toEqual(["Houston (city)", "Houston (county)"]);
  });
  it("lists ZIP codes that begin like the digits typed so far, and picks none of them", () => {
    expect(names("7502")).toEqual(["75024 (zip)"]);
    expect(findPlaces("750", list).map((p) => p.sure)).toEqual([false, false]);
    expect(names("75")).toEqual([]);
  });
  it("finds nothing in an address, an unknown ZIP code or empty text", () => {
    for (const text of ["", " ", "1500 Marilla St", "99999", "x", "500 dallas"]) expect(findPlaces(text, list), text).toEqual([]);
  });
});

describe("cityIn", () => {
  it.each([
    ["houston zoo", "Houston", "zoo"], ["zoo in Fort Worth", "Fort Worth", "zoo"], ["AT&T store, Plano, TX", "Plano", "AT&T store"],
    ["1500 Marilla St Dallas", "Dallas", "1500 Marilla St"], ["Texas A&M University College Station", "College Station", "Texas A&M University"],
    ["library ft worth", "Fort Worth", "library"], ["1500 Marilla St, Dallas, TX 75201", "Dallas", "1500 Marilla St"],
    ["1500 Marilla St Apt 5B, Dallas, Texas 75201-1234, USA", "Dallas", "1500 Marilla St"], ["901 K Ave, 75074", "Plano", "901 K Ave"],
  ])("%s: %s, and %s", (text, city, thing) => expect(cityIn(text, list)).toMatchObject({ city: { name: city }, thing }));
  it("prefers a better known city at the end to a small one at the beginning", () => {
    const [rivers, houston] = ["River Oaks", "Houston"].map((name) => [name, 0, 0, 30, -96, -1, -1, 1, 1]);
    const two = prepare({ counties: [["Harris", 30, -96, -1, -1, 1, 1]], cities: [houston, rivers], zips: [] });
    expect(cityIn("river oaks houston", two)).toMatchObject({ city: { name: "Houston" }, thing: "river oaks" });
  });
  it("is null without a city, or with nothing else", () => {
    for (const text of ["zoo", "Dallas", "Dallas, TX", "the Dallas", ""]) expect(cityIn(text, list), text).toBeNull();
  });
});

it.each([
  ["Plano, Texas", "Plano"], ["Texas State University", "Texas State University"], ["1500 Marilla St, Dallas, TX 75201", "1500 Marilla St, Dallas"],
  ["1100 Congress Ave #204, Austin, TX 78701, USA", "1100 Congress Ave, Austin"], ["1100 Congress Ave Suite 204", "1100 Congress Ave"],
  ["Unit 3 Cafe", "Unit 3 Cafe"], ["75201", "75201"], ["Texas", "Texas"], ["TX 75201", "TX"],
])("withoutState: %s is %s", (text, expected) => expect(withoutState(text)).toBe(expected));
