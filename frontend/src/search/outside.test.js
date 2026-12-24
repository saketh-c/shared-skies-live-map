import { expect, it } from "vitest";
import { cityElsewhere } from "./outside.js";

it.each([
  ["new orleans", "New Orleans"], ["New Orleans, LA", "New Orleans"], ["Oklahoma City, OK, USA", "Oklahoma City"], ["st louis", "Saint Louis"],
  ["Ju\u00e1rez", "Ju\u00e1rez"], ["Monterrey, M\u00e9xico", "Monterrey"], ["washington dc", "Washington DC"],
])("%s is outside Texas", (text, name) => expect(cityElsewhere(text)).toMatchObject({ kind: "elsewhere", name, outside: true, sure: true }));

it("means the city in Texas unless the other state is typed", () => {
  expect(cityElsewhere("santa fe", true)).toBeNull();
  expect(cityElsewhere("santa fe nm", true)).toMatchObject({ name: "Santa Fe", context: "New Mexico" });
});

it("needs the whole name and nothing else", () => {
  for (const text of ["new orl", "new orleans st galveston", "dallas", ""]) expect(cityElsewhere(text), text).toBeNull();
});
