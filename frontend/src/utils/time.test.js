import { describe, expect, it } from "vitest";
import { localStamp } from "./time.js";

describe("localStamp", () => {
  const now = new Date(2026, 11, 12, 18, 0).getTime();

  it("gives only the clock time for a stamp from today", () => {
    const iso = new Date(2026, 11, 12, 15, 5).toISOString();
    expect(localStamp(iso, "en", now)).toMatch(/^3:05\sPM$/);
  });

  it("adds the date for a stamp from an earlier day", () => {
    const iso = new Date(2026, 11, 11, 15, 5).toISOString();
    expect(localStamp(iso, "en", now)).toMatch(/^Dec 11, 3:05\sPM$/);
  });

  it("returns null for an unreadable stamp", () => {
    expect(localStamp("not a time", "en", now)).toBeNull();
  });
});
