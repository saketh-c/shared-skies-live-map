import { describe, expect, it } from "vitest";
import { findKnown } from "./known.js";
import { list } from "./sample.js";
import { prepare } from "./texasPlaces.js";
import places from "../data/places.json";
import knownPlaces from "../data/known_places.json";

const real = prepare(places, knownPlaces);

const names = (text) => findKnown(text, list).map((p) => p.name);

describe("findKnown", () => {
  it("keeps a place while the last word is being typed", () => {
    const typed = { "hobby airport": "William P. Hobby Airport", "love field": "Dallas Love Field", "rice university": "Rice University", "parkland memorial hospital": "Parkland Memorial Hospital",
      "dallas fort worth": "Dallas Fort Worth International Airport", "intercontinental airport": "George Bush Intercontinental Airport", "baylor university medical center": "Baylor University Medical Center" };
    for (const [text, name] of Object.entries(typed)) {
      for (let n = text.lastIndexOf(" ") + 2; n <= text.length; n++) expect(names(text.slice(0, n)), text.slice(0, n)).toContain(name);
    }
  });
  it("has an airport before its neighborhood while its nickname is typed", () => {
    for (const text of ["love", "love f", "love fiel"]) expect(findKnown(text, real)[0], text).toMatchObject({ name: "Dallas Love Field", sure: true });
    expect(findKnown("love fiel", real)[0].score).toBeGreaterThan(87.5); // the neighborhood has 87
    expect(findKnown("collin c", real)[0].name).toBe("Collin College Plano Campus"); // no airport
  });
  it("does not go to what one letter might mean", () => {
    expect(findKnown("austin u", list).some((p) => p.exact)).toBe(false);
    expect(findKnown("hobby air", list)[0]).toMatchObject({ name: "William P. Hobby Airport", exact: true });
  });
  it("takes one letter for the beginning of a word in the name only", () => {
    expect(names("austin c")).not.toContain("University of Texas at Austin"); // no "campus" in it
    expect(names("austin campus")).toContain("University of Texas at Austin");
  });
  it("is not sure of a hospital by words that every city has", () => {
    expect(findKnown("university medical", list).every((p) => !p.sure)).toBe(true);
    expect(findKnown("field", list)).toEqual([]); // alone, no Love Field
    expect(names("love field")).toEqual(["Dallas Love Field"]);
  });
  it("takes a word from the middle of a name only with the kind of place", () => {
    for (const text of ["padre island", "island", "space", "worth", "miller"]) expect(findKnown(text, real).filter((p) => p.exact), text).toEqual([]);
    expect(findKnown("padre island airport", real)[0]).toMatchObject({ context: "Brownsville", sure: true });
    expect(findKnown("miller airport", real)[0]).toMatchObject({ context: "McAllen", exact: true });
  });
  it("is not sure of a place that is named after something larger", () => {
    for (const text of ["north texas", "rio grande valley", "permian basin", "houston downtown", "grayson", "mclennan"]) {
      const found = findKnown(text, real);
      expect(found.length, text).toBeGreaterThan(0);
      expect(found.some((p) => p.sure || p.exact), text).toBe(false);
    }
    expect(findKnown("grayson college", real)[0]).toMatchObject({ name: "Grayson College", exact: true });
    expect(findKnown("gray", real).every((p) => !p.sure)).toBe(true); // a county, too
    expect(findKnown("baylor", real)[0]).toMatchObject({ name: "Baylor University", sure: true });
  });
  it("tells a college from a university", () => {
    expect(findKnown("dallas college", real)[0]).toMatchObject({ name: "Dallas College El Centro Campus", exact: true });
    expect(findKnown("dallas college", real).filter((p) => p.name.startsWith("University") && p.exact)).toEqual([]);
    expect(findKnown("university of dallas", real)[0].name).toBe("University of Dallas");
  });
  it("leaves room for what a word like \"la\" may become", () => {
    for (const text of ["white rock la", "lubbock la", "dallas in"]) expect(findKnown(text, real), text).toEqual([]);
    expect(findKnown("university of texas at", real).length).toBeGreaterThan(2);
    expect(findKnown("our lady of the", real)[0].name).toBe("Our Lady of the Lake University");
  });
  it("puts what one letter might mean below a name with that letter", () => {
    expect(findKnown("harris c", real)[0].score).toBeLessThan(81); // Harris County has more
    expect(findKnown("moun", real)).toEqual([]); // nor Mountain View before Mount Pleasant
    expect(findKnown("white rock medical ce", real)[0].name).toBe("White Rock Medical Center"); // but this is one
    expect(findKnown("baylor u", real)[0].name).toBe("Baylor University");
  });
  it("knows what an \"of\" is on the way to", () => {
    expect(findKnown("university of h", real).map((p) => p.name)).not.toContain("University Hospital");
    expect(findKnown("university of h", real)[0].name).toBe("University of Houston");
    expect(findKnown("children's hospital of dallas", real)[0].name).toBe("Children's Medical Center Dallas");
  });
  it("does not mistake the rest of a town's name for a place elsewhere", () => {
    const delRio = real.byName.get("del rio");
    expect(findKnown("del rio hospital", real, delRio)).toEqual([]);
    expect(findKnown("hospital el paso", real, real.byName.get("el paso"))[0].context).toBe("El Paso");
  });
  it("puts no half word in the middle of a name", () => {
    expect(findKnown("inter", list).every((p) => !p.exact)).toBe(true);
  });
  it.each([
    ["Dallas Love Field", "Dallas Love Field"], ["love field", "Dallas Love Field"], ["hobby", "William P. Hobby Airport"], ["hobby airport", "William P. Hobby Airport"],
    ["dfw airport", "Dallas Fort Worth International Airport"], ["houston airport", "William P. Hobby Airport"],
    ["ut austin", "University of Texas at Austin"], ["university of texas", "University of Texas at Austin"], ["texas a&m", "Texas A&M University"], ["tamu", "Texas A&M University"], ["smu", "Southern Methodist University"], ["smu dallas", "Southern Methodist University"],
    ["rice", "Rice University"], ["rice university houston", "Rice University"],
    ["parkland", "Parkland Memorial Hospital"], ["parkland hosp", "Parkland Memorial Hospital"], ["cook childrens fort worth", "Cook Children's Medical Center"],
  ])("%s is %s", (text, expected) => {
    expect(names(text)[0]).toBe(expected);
    expect(findKnown(text, list)[0]).toMatchObject({ kind: "place", sure: true });
  });
  it("puts the biggest first", () => {
    expect(names("dallas airport")).toEqual(["Dallas Fort Worth International Airport", "Dallas Love Field"]);
  });
  it("puts the whole name before a longer one", () => {
    expect(names("baylor university")).toEqual(["Baylor University", "Baylor University Medical Center"]);
    expect(names("baylor")[0]).toBe("Baylor University");
  });
  it("knows a code, but a city that begins like it comes first", () => {
    expect(findKnown("iah", list)[0]).toMatchObject({ name: "George Bush Intercontinental Airport", exact: true });
    expect(findKnown("dal", list)[0]).toMatchObject({ name: "Dallas Love Field", exact: false });
    expect(findKnown("dal", list)[0].score).toBeLessThan(70);
    expect(names("ut")).toEqual(["University of Texas at Austin"]);
  });
  it("leaves a neighborhood alone that a hospital is named after", () => {
    for (const text of ["stone oak", "stone oak san antonio"]) expect(names(text), text).toEqual([]);
    expect(names("stone oak hospital")).toEqual(["Methodist Hospital Stone Oak"]);
  });
  it("puts another name of a hospital below what the place search may have for it", () => {
    expect(findKnown("clear lake", list)[0].score).toBeLessThan(95);
    expect(findKnown("clear lake medical center", list)[0].score).toBeGreaterThan(95);
  });
  it("knows a kind of place before it is finished", () => {
    expect(names("parkland hos")).toEqual(["Parkland Memorial Hospital"]);
    expect(names("hobby air")).toEqual(["William P. Hobby Airport"]);
    for (const text of ["hos", "univ", "medical cen"]) expect(names(text), text).toEqual([]);
  });
  it("says whether it is the whole name", () => {
    expect(["rice university", "parkland hospital", "cook chil", "rice"].map((text) => findKnown(text, list)[0].exact)).toEqual([true, true, false, false]);
  });
  it("does not take a city, a kind of place or something else for one of them", () => {
    for (const text of ["dallas", "fort wor", "hospital", "texas", "medical center", "rice village", "smu bookstore", "sm", ""]) expect(names(text), text).toEqual([]);
  });
});
