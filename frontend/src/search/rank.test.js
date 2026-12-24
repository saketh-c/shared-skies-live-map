import { describe, expect, it } from "vitest";
import { mergePlaces, rankPlaces } from "./rank.js";
import { found, list } from "./sample.js";
import { findPlaces } from "./texasPlaces.js";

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
  it("drops the same house number in another town, but not close to the one that was typed", () => {
    const at = (km, where) => rankPlaces("10110 fm 2155 dalhart", found(["10110 Farm To Market Road 2155", where, "address"]).map((p) => ({ ...p, km, from: "dalhart" })), list);
    expect(at(400, "Houston")).toEqual([]);
    expect(at(18, "Conlen")).toMatchObject([{ sure: true }]);
  });
  it("wants the number of a farm road, but no direction of it", () => {
    expect(rankPlaces("175 cr 1240 dallas", found(["175 County Road 1190", "Dallas", "address"]), list)).toEqual([]);
    expect(best("3839 e fm 150 dallas", ["3839 Fm 150", "Dallas", "address"])).toMatchObject({ sure: true });
  });
  it("puts a street first only when a street is asked for", () => {
    const places = [["Preston Road", "Dallas", "street"], ["Preston Road Church", "Dallas"]];
    expect(order("preston rd dallas", ...places)[0]).toBe("Preston Road");
    expect(order("1200 main st", ["Main Street", "Dallas", "street"], ["1200 Main Street", "Dallas", "address"])[0]).toBe("1200 Main Street");
  });
  it("knows a street by its name without a direction, and a farm road by its full name", () => {
    expect(best("mesa st el paso", ["La Mesa Street", "El Paso", "street"], ["North Mesa Street", "El Paso", "street"])).toMatchObject({ name: "North Mesa Street", sure: true });
    expect(best("600 fm 3092 mckinney", ["600 South Farm-to-Market Road 3092", "McKinney", "address"])).toMatchObject({ sure: true });
  });
  it("puts the street with just the typed name first, and the one in the better known city", () => {
    expect(order("main street houston", ["North Main Street", "Houston", "street"], ["Main Street", "Houston", "street"])[0]).toBe("Main Street");
    expect(best("congress avenue", ["Congress Avenue", "Dalhart", "street"], ["Congress Avenue", "Austin", "street"]).context).toBe("Austin");
  });
  it("puts a state park before anything else with its name, but not before the city", () => {
    const parks = [["Palo Duro Canyon", "Houston"], ["Palo Duro Canyon Outfitters", "Dalhart"], ["Palo Duro Canyon State Park", "Dalhart"]];
    for (const text of ["palo duro canyon", "palo duro ca"]) expect(order(text, ...parks)[0], text).toBe("Palo Duro Canyon State Park");
    expect(best("mission", ["Mission Tejas State Park", "Houston"]).score).toBeLessThan(90);
    expect(best("mckinney falls", ["McKinney Falls", "Houston"], ["McKinney Falls State Park", "Austin"])).toMatchObject({ name: "McKinney Falls State Park", sure: true });
  });
  it("knows a neighborhood by the name without its trimmings", () => {
    expect(order("fifth ward", ["Fifth Ward Pregnancy Help Center", "Houston"], ["Greater Fifth Ward", "Houston", "area"])[0]).toBe("Greater Fifth Ward");
    expect(order("bishop arts", ["Bishop Arts Hotel", "Dallas"], ["Bishop Arts District", "Dallas", "area"])[0]).toBe("Bishop Arts District");
  });
  it("puts the whole name before places that only might be meant", () => {
    const places = found(["Austin High School", "Austin"], ["West Austin High School", "Houston"]).map((p, i) => ({ ...p, km: i * 300 }));
    expect(rankPlaces("west austin high school", places, list)[0].name).toBe("West Austin High School");
  });
  it("knows a school by its name and the kind of it, whatever town is in the name", () => {
    expect(best("mission bend elementary", ["Mission Bend Elementary School", "Houston"])).toMatchObject({ sure: true });
  });
  it("knows a name with its own town behind it", () => {
    expect(best("big bend high school terlingua", ["Big Bend High School", "Terlingua"])).toMatchObject({ sure: true });
  });
  it("stays sure of a place while the rest of its name or address is typed", () => {
    const typed = [["1500 marilla street dallas tx", "1500 Marilla Street", "Dallas", "address"], ["memorial park houston", "Memorial Park", "Houston"], ["dallas museum of art", "Dallas Museum of Art", "Dallas"],
      ["museum district houston", "Museum District", "Houston", "area"], ["congress avenue austin", "Congress Avenue", "Austin", "street"], ["south congress austin", "South Congress", "Austin", "area"]];
    for (const [text, name, where, kind] of typed) {
      for (let n = text.indexOf(" ", 5) + 2; n <= text.length; n++) expect(best(text.slice(0, n), [name, where, kind]), text.slice(0, n)).toMatchObject({ sure: true, named: true });
    }
  });
  it("does not take one letter of a street for another", () => {
    expect(best("1500 avenue a", ["1500 Avenue B", "Dallas", "address"]).sure).toBe(false);
  });
  it("knows a county from a neighborhood of that name, and the big ones while they are typed", () => {
    const rows = (text) => mergePlaces(findPlaces(text, list), rankPlaces(text, found(["Tarrant", "Plano", "area"], ["Tarrytown", "Austin", "area"], ["Collin", "Austin", "area"]), list)).map((p) => `${p.name} (${p.kind})`);
    expect(rows("tarrant").slice(0, 2)).toEqual(["Tarrant (county)", "Tarrant (area)"]);
    expect(rows("tarr")[0]).toBe("Tarrant (county)");
    expect(rows("collin")[0]).toBe("Collin (county)");
  });
  it("is not sure of a part of a city that is only called North", () => {
    expect(rankPlaces("north texas", found(["North", "Dallas", "area", "whosonfirst"]), list)[0].sure).toBe(false);
  });
  it("puts plaques last", () => {
    expect(order("dallas refinery", ["First Dallas Refinery, The", "Dallas"], ["Lone Star Dallas Refinery Office", "Dallas"])[0]).toBe("Lone Star Dallas Refinery Office");
  });
  it("takes the branch that the place search puts first", () => {
    const branches = found(["Whataburger", "Houston", "place", "foursquare"], ["Whataburger", "Houston"]).map((p, i) => ({ ...p, km: 5 + i * 20 }));
    expect(rankPlaces("whataburger houston", branches, list)).toMatchObject([{ source: "foursquare" }]);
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

describe("mergePlaces and a city", () => {
  const city = { kind: "city", name: "San Antonio", plain: "san antonio", context: "Bexar", sure: true };
  it("puts it before a neighborhood with its name", () => {
    const all = mergePlaces([{ ...city, score: 84 }], [{ kind: "area", name: "San Antonio", context: "El Paso", score: 97 }]);
    expect(all.map((p) => p.kind)).toEqual(["city", "area"]);
  });
  it("puts it before what is named after it as long as its name is not finished", () => {
    const zoo = { kind: "place", name: "San Antonio Zoo", context: "San Antonio", score: 90 };
    expect(mergePlaces([{ ...city, score: 84 }], [zoo])[0]).toMatchObject({ kind: "city" });
  });
  it("puts a big city before everything else that begins like the typed letters, except a whole name", () => {
    const [half, whole] = [false, true].map((w) => ({ kind: "area", name: w ? "Sant" : "Santa Rita", context: "Austin", score: 95, whole: w }));
    const big = { ...city, rank: 1, score: 84 };
    expect(mergePlaces([big], [half])[0]).toMatchObject({ kind: "city" });
    expect(mergePlaces([big], [whole])[0]).toMatchObject({ name: "Sant" });
    expect(mergePlaces([{ ...big, rank: 500 }], [half])[0]).toMatchObject({ name: "Santa Rita" });
  });
  it("leaves out what is only another record of it", () => {
    const record = { kind: "place", name: "San Antonio", context: "San Antonio", score: 90 };
    expect(mergePlaces([{ ...city, score: 90 }], [record, { ...record, context: "Bexar County" }]).map((p) => p.context)).toEqual(["Bexar"]);
  });
  it("does so only when it is no guess", () => {
    const other = { kind: "place", name: "San Antonio", context: "Dallas", score: 90 };
    expect(mergePlaces([{ ...city, score: 84, guess: true }], [other])[0]).toMatchObject({ context: "Dallas" });
  });
});

it("mergePlaces puts a campus with the typed name before a well-known place that only has the words, but no plaque", () => {
  const known = { kind: "place", name: "UT Southwestern Medical Center", context: "Dallas", score: 96, sure: true };
  const other = (id) => ({ kind: "place", name: "Southwestern University", context: "Georgetown", score: 92, sure: true, whole: true, id });
  expect(mergePlaces([known], [other("openstreetmap:venue:way/1")])[0].name).toBe("Southwestern University");
  expect(mergePlaces([known], [other("openstreetmap:venue:node/1")])[0].name).toBe("UT Southwestern Medical Center");
  expect(mergePlaces([{ ...known, whole: true }], [other("openstreetmap:venue:way/1")])[0].name).toBe("UT Southwestern Medical Center");
});

it("mergePlaces shows a place once that both have", () => {
  const field = { kind: "place", name: "Dallas Love Field", context: "Dallas" };
  expect(mergePlaces([{ ...field, score: 99 }], [{ ...field, score: 92 }, { ...field, name: "The Dallas Love Field", score: 90 }])).toHaveLength(1);
});

it("trusts the whole name of a school although a city is in it", () => {
  const [school] = rankPlaces("dallas high school", [...found(["Dallas High School", "Austin"])], list);
  expect(school).toMatchObject({ name: "Dallas High School", sure: true });
});
