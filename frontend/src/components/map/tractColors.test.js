import { describe, expect, it } from "vitest";
import { NO_DATA_COLOR, TRACT_STRENGTH, tractColorExpression, tractFill } from "./tractColors.js";

/** The color the expression gives a tract, as the map engine would work it out. */
const colorOf = (expression, id) => {
  if (typeof expression === "string") return expression;
  const [op, input, ...rest] = expression;
  expect([op, input]).toEqual(["match", ["id"]]);
  for (let i = 0; i < rest.length - 1; i += 2) if (rest[i].includes(id)) return rest[i + 1];
  return rest.at(-1);
};

describe("tractFill", () => {
  it("is the tract's own color, stronger under the pointer and when selected", () => {
    const list = [{ geoid: "48001950100", color: "#22c55e" }];
    const [op, name, value, [make, ...channels]] = tractFill(list);
    expect([op, name, make]).toEqual(["let", "rgba", "rgba"]);
    expect(value).toEqual(["to-rgba", tractColorExpression(list)]);
    expect(channels).toEqual([["at", 0, ["var", "rgba"]], ["at", 1, ["var", "rgba"]], ["at", 2, ["var", "rgba"]], TRACT_STRENGTH]);
    expect(TRACT_STRENGTH.filter((x) => typeof x === "number")).toEqual([0.95, 0.92, 0.7]);
  });
  it("is one plain color while there is nothing to show", () => {
    expect(tractFill(null)).toBe(NO_DATA_COLOR);
  });
});

describe("tractColorExpression", () => {
  it("gives every tract the color the backend sent for it", () => {
    const list = [
      { geoid: "48001950100", color: "#22c55e" }, { geoid: "48113012208", color: "#eab308" },
      { geoid: "48201100001", color: "#22c55e" },
    ];
    const expression = tractColorExpression(list);
    for (const { geoid, color } of list) expect(colorOf(expression, Number(geoid))).toBe(color);
    expect(colorOf(expression, 48999999999)).toBe(NO_DATA_COLOR);
  });
  it("lists each tract once, since the engine rejects repeated ids", () => {
    const expression = tractColorExpression([
      { geoid: "48001950100", color: "#111111" }, { geoid: "48001950100", color: "#222222" },
    ]);
    expect(expression).toEqual(["match", ["id"], [48001950100], "#111111", NO_DATA_COLOR]);
  });
  it("is one plain color while there is nothing to show", () => {
    expect(tractColorExpression(null)).toBe(NO_DATA_COLOR);
    expect(tractColorExpression([])).toBe(NO_DATA_COLOR);
    expect(tractColorExpression([{ geoid: "x", color: "#111111" }, { geoid: "48001950100" }, null])).toBe(NO_DATA_COLOR);
  });
});
