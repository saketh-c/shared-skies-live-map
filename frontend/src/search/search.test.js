import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { list } from "./sample.js";

/** What the place search has: words asked for -> [name, where, layer, position]. Other words find nothing. */
let places;
let server; // the answer of the site's own lookup, or an error
let fetch;
let search;

const feature = ([name, where, layer = "poi", at = null]) => ({
  properties: { name, layer, gid: `openstreetmap:${layer}:${name}`, coarse_location: where ? `${where}, TX, USA` : "Texas, USA" },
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
    const towns = url.searchParams.get("layers") === "locality" ? "towns: " : "";
    const found = places[towns + (url.searchParams.get("text") ?? url.searchParams.get("ids"))] ?? [];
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
  it("knows what people put around the name of a city", () => {
    for (const text of ["air quality in dallas", "calidad del aire en Dallas", "Dallas AQI"]) expect(here(text)[0], text).toMatchObject({ name: "Dallas", exact: true });
    for (const text of ["What's the air quality in Dallas?", "how is the air quality in dallas today", "air quality alert dallas", "dust storm dallas", "air quality in the dallas", "wildfire smoke dallas", "cuál es la calidad del aire en dallas"]) {
      expect(here(text)[0], text).toMatchObject({ name: "Dallas", exact: true });
    }
    expect(here("air quality in dalh")).toEqual([]);
  });
  it("knows airports, colleges and hospitals, and cities outside Texas", () => {
    expect(here("love field")[0]).toMatchObject({ kind: "place", name: "Dallas Love Field", context: "Dallas", sure: true, exact: true });
    expect(here("new orleans")[0]).toMatchObject({ kind: "elsewhere", name: "New Orleans", context: "Louisiana", outside: true });
  });
  it("knows a city by what it is called in full", () => {
    for (const text of ["city of dallas", "Dallas city", "City of Dallas, TX", "ciudad de dallas"]) expect(here(text)[0], text).toMatchObject({ kind: "city", name: "Dallas", exact: true });
    expect(here("dallas city hall")).toEqual([]);
    expect(here("oklahoma city")[0]).toMatchObject({ kind: "elsewhere" });
  });
  it("knows a city with its county behind it", () => {
    for (const text of ["McKinney, Collin County, TX", "mckinney collin county"]) expect(here(text)[0], text).toMatchObject({ kind: "city", name: "McKinney", exact: true });
    expect(here("Collin County, TX")[0]).toMatchObject({ kind: "county", name: "Collin" });
  });
  it("needs nothing but the text to begin with", () => expect(search.searchHere("dallas")).toEqual([]));
});

describe("wantsMore", () => {
  it.each([
    ["houston zoo", true], ["dallas", true], ["a&m", true], ["75201", false], ["32.78, -96.8", false], ["da", false], ["750", false],
    ["1500 ma", false], ["1500 mar", true], ["near me", false], ["air quality", false], ["constructor", true],
  ])("%s: %s", (text, expected) => expect(search.wantsMore(text, search.searchHere(text, { list }))).toBe(expected));
});

describe("searchAround", () => {
  const names = async (text) => (await search.searchAround(text, { list })).places.map((p) => p.name);
  it("asks no more when the first answer has the typed name", async () => {
    places = { "houston zoo": [["Houston Zoo", "Houston"]], zoo: [["Zoo Bar", "Houston"]] };
    expect(await names("houston zoo")).toEqual(["Houston Zoo"]);
    expect(asked()).toEqual(["autocomplete houston zoo"]);
  });
  it("also looks up a thing in a city by itself, near that city", async () => {
    places = { "houston airport": [["Houston Airport Marriott", "Houston"]], airport: [["William P. Hobby Airport", "Houston"]] };
    expect((await names("houston airport"))[0]).toBe("William P. Hobby Airport");
    expect(asked().slice(0, 2)).toEqual(["autocomplete houston airport", "autocomplete airport"]);
    expect(fetch.mock.calls.map(([url]) => new URL(url).searchParams.get("focus.point.lat"))).toEqual(["29.8", "29.8", null]);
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
  it.each([
    ["940 W FM 544 plano", "940 fm 544 plano"], ["600 fm 3092 plano", "600 farm to market 3092 plano"], ["600 cr 604 plano", "600 county road 604"],
    ["12800 state hwy 64 e plano", "12800 highway 64 plano"], ["797 sam bass rd col", "797 sam bass rd"], ["Town Hall, 940 W FM 544, Plano, TX 75074", "940 fm 544 plano"],
  ])("tries another way to write an address: %s as %s", async (text, way) => {
    places = { [way]: [[way.replace(/ plano$/, ""), "Plano", "address"]] };
    expect(await names(text)).toHaveLength(1);
  });
  it("looks for nothing else when a town has the whole name", async () => {
    await names("Highland Park");
    expect(asked()).toEqual(["autocomplete Highland Park"]);
  });
  it("asks nothing new while a ZIP code is typed", async () => {
    places = { "1500 marilla st, dallas, tx": [["1500 Marilla Street", "Dallas", "address"]] };
    for (const zip of ["", " 7", " 752", " 7520"]) expect(await names(`1500 marilla st, dallas, tx${zip}`)).toEqual(["1500 Marilla Street"]);
    expect(asked()).toEqual(["autocomplete 1500 marilla st, dallas, tx"]);
  });
  it("leaves out middle initials, and knows a lake that is on record as a reservoir", async () => {
    places = { "barton middle school dallas": [["Barton Middle School", "Dallas"]], "cedar creek reservoir": [["Cedar Creek Reservoir", "Dallas"]] };
    expect(await names("r c barton middle school dallas")).toEqual(["Barton Middle School"]);
    expect(await names("cedar creek lake")).toEqual(["Cedar Creek Reservoir"]);
  });
  it("looks for a small town that the page does not know", async () => {
    places = { "brock tx": [["Brock Park", "Houston"]], "towns: brock tx": [["Brock", ""]].map((t) => [...t, "locality"]) };
    expect((await search.searchAround("brock tx", { list })).places).toMatchObject([{ kind: "community", name: "Brock", context: "", sure: true }]);
    places = { "towns: dalhart tx": [["Dalhart", "", "locality"]] };
    expect(await names("dalhart tx")).toEqual([]); // the page has it itself
  });
  it("also looks up a Spanish search in English, and takes what fits better", async () => {
    places = { "lago conroe": [["Lago del Bosque", "Houston"]], "lake conroe": [["Lake Conroe", "Houston"]], "lago vista": [["Lago Vista", "Austin"]], "lake vista": [["Lake Vista Church", "Austin"]] };
    expect(await names("lago conroe")).toEqual(["Lake Conroe"]);
    expect(await names("lago vista")).toEqual(["Lago Vista"]);
  });
  it("finds nothing for the air alone, and is not sure what is near a visitor", async () => {
    places = { hospital: [["Hospital District", "Dallas", "neighbourhood"]] };
    for (const text of ["air quality", "near me"]) expect(await search.searchAround(text, { list }), text).toEqual({ places: [], text });
    expect(fetch).not.toHaveBeenCalled();
    expect((await search.searchAround("hospital near me", { list })).places).toMatchObject([{ sure: false }]);
    expect((await search.searchAround("hospital near me", { list, near: { lat: 32.8, lon: -96.8 } })).places).toMatchObject([{ sure: true }]);
  });
  it("stops looking when the visitor has typed on", async () => {
    await search.searchAround("huston qwxzv", { list, still: () => false });
    expect(asked()).toEqual(["autocomplete huston qwxzv"]);
    await search.searchAround("houston qwxzv", { list, still: () => false }); // nor the thing by itself
    expect(asked()).toEqual(["autocomplete huston qwxzv", "autocomplete houston qwxzv"]);
  });
  it("looks for a mall or a church by the rest of its name in the end", async () => {
    places = { northpark: [["NorthPark Center", "Dallas"]] };
    expect(await search.searchAround("northpark mall", { list })).toMatchObject({ text: "northpark", places: [{ name: "NorthPark Center", sure: true }] });
  });
  it("takes the centro of a city for its downtown", async () => {
    places = { "centro de dallas": [["Centro de Dallas Taqueria", "Dallas"]], "downtown dallas": [["Downtown", "Dallas", "neighbourhood"]] };
    expect(await names("centro de dallas")).toEqual(["Downtown"]);
  });
  it("asks once for anything else", async () => {
    places = { "love field": [["Dallas Love Field", "Dallas"]] };
    expect(await names("love field")).toEqual(["Dallas Love Field"]);
    expect(asked()).toHaveLength(1);
  });
  it("repairs a search that finds nothing, and says what it looked up", async () => {
    places = { "houston zoo": [["Houston Zoo", "Houston"]], "zoo houston": [["Houston Zoo", "Houston"]] };
    expect(await search.searchAround("huston zoo", { list })).toMatchObject({ text: "houston zoo", respelled: "houston zoo", places: [{ name: "Houston Zoo", sure: true }] });
    expect(await search.searchAround("zoologico de huston", { list })).toMatchObject({ text: "zoo houston", respelled: "zoologico de houston" });
    expect((await search.searchAround("zoologico de houston", { list })).respelled).toBeUndefined(); // only translated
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
  it("offers the town or the ZIP code of an address that is not on record", async () => {
    const rows = async (text) => search.combine(text, [], await more(text), list);
    expect(await rows("609 qwxzv rd dallas")).toMatchObject([{ kind: "city", name: "Dallas", sure: false }]);
    expect(await rows("609 qwxzv rd, Dallas, TX 75201")).toMatchObject([{ kind: "zip", name: "75201", sure: false }]);
    places = { "610 qwxzv rd dallas": [["610 Qwxzv Road", "Dallas", "address"]] };
    expect(await rows("610 qwxzv rd dallas")).toMatchObject([{ kind: "address", sure: true }]);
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
  it("has no answer for the air alone", async () => {
    expect(await search.searchFully("air quality near me", { list })).toEqual([]);
    expect(fetch).not.toHaveBeenCalled();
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
