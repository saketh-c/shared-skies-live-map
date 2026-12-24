import { describe, expect, it } from "vitest";
import { plain, repair, shorten, slips } from "./words.js";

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

describe("repair", () => {
  const cities = ["houston", "dallas", "corpus", "christi", "worth"];
  it.each([
    ["huston zoo", "houston zoo"],
    ["parkland hosptial", "parkland hospital"],
    ["corpus cristi", "corpus christi"],
    ["aeropuerto de dallas", "airport dallas"],
    ["Zoológico de Houston", "zoo houston"],
    ["parques en dallas", "park dallas"],
    ["att stadium", "at&t stadium"],
  ])("%s becomes %s", (text, expected) => expect(repair(text, cities)).toBe(expected));
  it("leaves alone what is right, or nothing it knows", () => {
    expect(repair("dallas zoo", cities)).toBeNull();
    expect(repair("1500 marilla st", cities)).toBeNull();
    expect(repair("qwxzv", cities)).toBeNull();
  });
});
