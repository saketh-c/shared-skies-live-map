import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { list } from "./sample.js";

/** What the place search has: words asked for -> [name, where, layer, position]. Other words find nothing. */
let places;
let server; // the answer of the site's own lookup, or an error
let fetch;
let search;

const feature = ([name, where, layer = "poi", at = null]) => ({
  properties: { name, layer, gid: `openstreetmap:${layer}:${name}`, coarse_location: `${where}, TX, USA` },
  geometry: at && { type: "Point", coordinates: at },
});
const asked = () => fetch.mock.calls.map(([url]) => new URL(url, "http://site")).map((u) => `${u.pathname.split("/").pop()} ${u.searchParams.get("text") ?? u.searchParams.get("ids") ?? u.searchParams.get("q")}`);

beforeEach(async () => {
  vi.resetModules();
  places = {};
  server = [];
  vi.stubGlobal("fetch", fetch = vi.fn(async (address) => {
    const url = new URL(address, "http://site");
    if (url.pathname === "/api/geocode") {
      if (server instanceof Error) throw server;
      return new Response(JSON.stringify(server));
    }
    const found = places[url.searchParams.get("text") ?? url.searchParams.get("ids")] ?? [];
    if (found instanceof Error) throw found;
    return new Response(JSON.stringify({ features: found.map(feature) }));
  }));
  search = await import("./search.js");
});
afterEach(() => vi.unstubAllGlobals());

describe("searchHere", () => {
  const tracts = [{ geoid: "48113019213", county: "Dallas", lat: 32.9, lon: -96.7 }, { geoid: "48201980700", county: "Harris", lat: 29.7, lon: -95.4 }, { geoid: "48453980700", county: "Travis", lat: 30.2, lon: -97.7 }];
  const here = (text) => search.searchHere(text, { list, tracts });
  it("knows coordinates, and whether they are in Texas", () => {
    expect(here("30.2672, -97.7431")).toMatchObject([{ kind: "coordinates", name: "30.2672, -97.7431", sure: true, outside: false }]);
    expect(here("40.7128, -74.006")).toMatchObject([{ outside: true }]);
    expect(here("31.9, -106.6")).toMatchObject([{ outside: false }]); // the far west of El Paso County
  });
  it("knows census tracts by GEOID and by number", () => {
    expect(here("48113019213")).toMatchObject([{ kind: "tract", name: "192.13", geoid: "48113019213", sure: true }]);
    expect(here("tract 192.13")).toMatchObject([{ geoid: "48113019213", sure: true }]);
    expect(here("Census Tract 9807").map((p) => [p.context, p.sure])).toEqual([["Harris", false], ["Travis", false]]);
    for (const text of ["tract 9807 travis", "Tracto censal 9807, Travis County"]) expect(here(text)).toMatchObject([{ geoid: "48453980700", sure: true }]);
    expect(here("tract 192.1")).toEqual([]);
  });
  it("needs nothing but the text to begin with", () => expect(search.searchHere("dallas")).toEqual([]));
});

describe("wantsMore", () => {
  it.each([
    ["houston zoo", true], ["dallas", true], ["a&m", true], ["75201", false], ["32.78, -96.8", false], ["da", false], ["750", false],
  ])("%s: %s", (text, expected) => expect(search.wantsMore(text, search.searchHere(text, { list }))).toBe(expected));
});

describe("searchAround", () => {
  const names = async (text) => (await search.searchAround(text, { list })).places.map((p) => p.name);
  it("also looks up a thing in a city by itself, near that city", async () => {
    places = { "houston airport": [["Houston Airport Marriott", "Houston"]], airport: [["William P. Hobby Airport", "Houston"]] };
    expect((await names("houston airport"))[0]).toBe("William P. Hobby Airport");
    expect(asked()).toEqual(["autocomplete houston airport", "autocomplete airport"]);
    expect(new URL(fetch.mock.calls[1][0]).searchParams.get("focus.point.lat")).toBe("29.8");
  });
  it("looks up one of a kind for many", async () => {
    places = { park: [["Memorial Park", "Houston"]] };
    expect(await names("parks in houston")).toEqual(["Memorial Park"]);
    expect(await names("parks")).toEqual(["Memorial Park"]);
  });
  it("also looks up a name with Texas in front without it", async () => {
    places = { "a&m": [["Texas A&M University", "College Station"]] };
    expect(await names("texas a&m")).toEqual(["Texas A&M University"]);
  });
  it("knows an address as it stands on a letter", async () => {
    places = { "1500 Marilla St, Dallas, TX 75201": [["1500 Marilla Street", "Dallas", "address"]] };
    expect((await search.searchAround("1500 Marilla St Apt 5, Dallas, TX 75201", { list })).places).toMatchObject([{ name: "1500 Marilla Street", sure: true }]);
    expect((await search.searchAround("1500 Marilla St, Dallas, TX 75201", { list })).places).toMatchObject([{ sure: true }]);
  });
  it("asks once for anything else", async () => {
    places = { "love field": [["Dallas Love Field", "Dallas"]] };
    expect(await names("love field")).toEqual(["Dallas Love Field"]);
    expect(asked()).toHaveLength(1);
  });
  it("repairs a search that finds nothing, and says what it looked up", async () => {
    places = { "houston zoo": [["Houston Zoo", "Houston"]] };
    expect(await search.searchAround("huston zoo", { list })).toMatchObject({ text: "houston zoo", places: [{ name: "Houston Zoo", sure: true }] });
    expect(await search.searchAround("huston qwxzv", { list })).toEqual({ text: "huston qwxzv", places: [] });
  });
  it("fails only when nothing could be asked", async () => {
    places = { "houston zoo": new TypeError("offline"), zoo: [["Houston Zoo", "Houston"]] };
    expect(await names("houston zoo")).toEqual(["Houston Zoo"]);
    places = { "love field": new TypeError("offline") };
    await expect(search.searchAround("love field", { list })).rejects.toThrow("offline");
  });
});

describe("combine", () => {
  const more = async (text) => ({ for: text, ...(await search.searchAround(text, { list })) });
  const show = (text, answer) => search.combine(text, search.searchHere(text, { list }), answer, list).map((p) => p.name);
  it("puts the page's own finds and the places in one list", async () => {
    places = { dallas: [["Dallas Zoo", "Dallas"]] };
    expect(show("dallas", null)).toEqual(["Dallas", "Dallas", "West Dallas"]); // the city, the county and a community
    expect(show("dallas", await more("dallas"))).toEqual(["Dallas", "Dallas", "Dallas Zoo", "West Dallas"]);
  });
  it("keeps what still fits from an earlier answer while the next one is on its way", async () => {
    places = { "houston z": [["Houston Zoo", "Houston"], ["Houston Zen Center", "Houston"]] };
    expect(show("houston zoo", await more("houston z"))).toEqual(["Houston Zoo"]);
  });
  it("shows the city that a misspelled name was meant to be", async () => {
    places = { "corpus christi": [["Corpus Christi Cathedral", "Corpus Christi"]] };
    expect(show("corpus cristi", await more("corpus cristi"))[0]).toBe("Corpus Christi");
  });
});

describe("searchFully", () => {
  const ADDRESS = "2300 W Main St, Richardson";
  it("finds an address that no suggestion has", async () => {
    places = { [ADDRESS]: [["2300 West Main Street", "Richardson", "address", [-96.75, 32.95]]] };
    expect(await search.searchFully(ADDRESS, { list })).toMatchObject([{ name: "2300 West Main Street", lat: 32.95, lon: -96.75, sure: true }]);
  });
  it("does not take the same address in another city for it", async () => {
    places = { [ADDRESS]: [["2300 West Main Street", "Houston", "address", [-95.4, 29.8]]] };
    expect((await search.searchFully(ADDRESS, { list })).some((p) => p.sure)).toBe(false);
  });
  it("does not take the city for a street corner in it", async () => {
    places = { "elm st & main st dallas": [["Dallas", "Texas", "locality", [-96.8, 32.8]]] };
    expect(await search.searchFully("elm st & main st dallas", { list })).toEqual([]);
  });
  it("asks the site's own server when the place search has nothing or does not answer", async () => {
    server = [{ name: "Old Red Museum", display_name: "Old Red Museum, 100 South Houston Street, Dallas, Dallas County, Texas, 75202, United States", lat: "32.7786", lon: "-96.8066" }, { name: "Elsewhere", display_name: "Elsewhere, Oklahoma", lat: "35.5", lon: "-97.5" }];
    const expected = [{ kind: "place", name: "Old Red Museum", context: "100 South Houston Street, Dallas", lat: 32.7786, lon: -96.8066, sure: true }];
    expect(await search.searchFully("old red museum", { list })).toMatchObject(expected);
    places = { "old red museum": new TypeError("offline") };
    expect(await search.searchFully("old red museum", { list, lang: "es" })).toMatchObject(expected);
    expect(fetch.mock.calls.at(-1)[1].headers["Accept-Language"]).toBe("es");
  });
  it("fails when nobody answers", async () => {
    places = { "old red museum": new TypeError("offline") };
    server = new TypeError("server asleep");
    await expect(search.searchFully("old red museum", { list })).rejects.toThrow("offline");
  });
});

describe("locate", () => {
  const ZOO = { kind: "place", name: "Houston Zoo", context: "Houston", id: "zoo" };
  it("gives a result its position", async () => {
    places = { zoo: [["Houston Zoo", "Houston", "poi", [-95.39, 29.71]]] };
    expect(await search.locate(ZOO)).toMatchObject({ name: "Houston Zoo", lat: 29.71, lon: -95.39 });
    const dallas = search.searchHere("dallas", { list })[0];
    expect(await search.locate(dallas)).toBe(dallas);
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it("asks the server when the place search cannot say", async () => {
    places = { zoo: new TypeError("offline") };
    server = [{ name: "Houston Zoo", display_name: "Houston Zoo, Houston", lat: "29.71", lon: "-95.39" }];
    expect(await search.locate(ZOO)).toMatchObject({ name: "Houston Zoo", lat: 29.71 });
    expect(asked()).toEqual(["place_details zoo", "geocode Houston Zoo, Houston"]);
    server = [];
    expect(await search.locate({ ...ZOO, id: "unknown" })).toBeNull();
  });
});
