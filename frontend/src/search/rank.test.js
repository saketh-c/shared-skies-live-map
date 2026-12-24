import { describe, expect, it } from "vitest";
import { mergePlaces, rankPlaces } from "./rank.js";
import { found, list } from "./sample.js";

const order = (text, ...places) => rankPlaces(text, found(...places), list).map((p) => p.name);
const best = (text, ...places) => rankPlaces(text, found(...places), list)[0];

describe("rankPlaces", () => {
  it("puts the place itself before what stands at it or is named after it", () => {
    expect(order("love field", ["Inwood/Love Field", "Dallas"], ["Ramada Dallas Love Field Airport", "Dallas"], ["Love Field Parking Garage B", "Dallas"], ["Dallas Love Field", "Dallas"])[0])
      .toBe("Dallas Love Field");
    expect(order("houston zoo", ["Houston Zoo Map #4", "Houston"], ["Houston Zoo Gift Shop", "Houston"], ["Houston Zoo", "Houston"])[0]).toBe("Houston Zoo");
  });
  it("knows which places are of the kind that is asked for", () => {
    const names = order("houston airport", ["Houston Airport Interfaith Chapel", "Houston"], ["Courtyard Houston Hobby Airport", "Houston"],
      ["William P. Hobby Airport", "Houston"], ["George Bush Intercontinental Airport - Houston", "Houston"]);
    expect(names.slice(0, 2).sort()).toEqual(["George Bush Intercontinental Airport - Houston", "William P. Hobby Airport"]);
  });
  it("finds a name by its first letters", () => {
    expect(best("smu", ["Smurfit Kappa", "Dallas"], ["SMU Boulevard Station", "Dallas"], ["Southern Methodist University", "Dallas"]).name).toBe("Southern Methodist University");
  });
  it("trusts the place search's first find when the name says nothing", () => {
    expect(best("nasa", ["Lyndon B. Johnson Space Center", "Houston"], ["Pho NASA", "Houston"])).toMatchObject({ name: "Lyndon B. Johnson Space Center", sure: true });
  });
  it("prefers the city that is asked for, and never goes elsewhere without asking", () => {
    expect(rankPlaces("starbucks plano", found(["Starbucks", "Corpus Christi"], ["Starbucks", "Plano"], ["Starbucks", "Houston"]), list).map((p) => [p.context, p.sure]))
      .toEqual([["Plano", true], ["Corpus Christi", false], ["Houston", false]]);
  });
  it("counts a town inside the city as close", () => {
    expect(best("armstrong elementary dallas", ["Armstrong Elementary School", "Highland Park"]).sure).toBe(true);
  });
  it("wants the house number that was typed, in the city that was typed", () => {
    const sure = (text, name, where) => best(text, [name, where, "address"]).sure;
    expect(sure("1500 marilla st dallas", "1500 Marilla Street", "Dallas")).toBe(true);
    expect(sure("1500 marilla st", "1500 Marilla Street", "Dallas")).toBe(true);
    expect(sure("1500 marilla st dallas", "1501 Marilla Street", "Dallas")).toBe(false);
    expect(sure("2300 w main st richardson", "2300 West Main Street", "Houston")).toBe(false);
  });
  it("puts a street first only when a street is asked for", () => {
    const places = [["Preston Road", "Dallas", "street"], ["Preston Road Church", "Dallas"]];
    expect(order("preston rd dallas", ...places)[0]).toBe("Preston Road");
    expect(order("1200 main st", ["Main Street", "Dallas", "street"], ["1200 Main Street", "Dallas", "address"])[0]).toBe("1200 Main Street");
  });
  it("names a place in a city once", () => {
    expect(order("starbucks", ["Starbucks", "Dallas"], ["Starbucks", "Dallas"], ["Starbucks", "Plano"])).toHaveLength(2);
  });
});

it("mergePlaces keeps room for the places among many cities", () => {
  const own = Array.from({ length: 6 }, (_, i) => ({ name: `City ${i}`, score: 80 - i }));
  expect(mergePlaces(own, [])).toHaveLength(6);
  const all = mergePlaces(own, [{ name: "Museum", score: 50 }, { name: "Zoo", score: 90 }]);
  expect(all[0].name).toBe("Zoo");
  expect(all.map((p) => p.name)).toContain("Museum");
});

it("mergePlaces puts a city before a neighborhood with its name", () => {
  const all = mergePlaces([{ kind: "city", name: "San Antonio", score: 84 }], [{ kind: "area", name: "San Antonio", score: 86 }]);
  expect(all.map((p) => p.kind)).toEqual(["city", "area"]);
});

it("trusts the whole name of a school although a city is in it", () => {
  const [school] = rankPlaces("dallas high school", [...found(["Dallas High School", "Austin"])], list);
  expect(school).toMatchObject({ name: "Dallas High School", sure: true });
});
