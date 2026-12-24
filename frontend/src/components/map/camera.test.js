import { describe, expect, it } from "vitest";
import {
  clearPadding, COVERS, easeInOut, fitZoom, flightMs, inClearView, keepOnTexas, MAX_ZOOM, minZoomFor, stateView, TEXAS,
} from "./camera.js";

const DALLAS = [-97.16, 32.33, -96.47, 33.09];
const mercY = (lat) => {
  const s = Math.sin((lat * Math.PI) / 180);
  return 0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI);
};
/** Where a place is on a map of the given size, in pixels. */
const project = ([lon, lat], { center, zoom }, width, height) => {
  const px = 512 * 2 ** zoom;
  return [width / 2 + ((lon - center[0]) / 360) * px, height / 2 + (mercY(lat) - mercY(center[1])) * px];
};

describe("fitZoom", () => {
  it("fills the free space exactly", () => {
    const zoom = fitZoom(DALLAS, 1000, 800, { top: 20, right: 300, bottom: 20, left: 60 });
    const px = 512 * 2 ** zoom;
    const w = ((DALLAS[2] - DALLAS[0]) / 360) * px;
    const h = (mercY(DALLAS[1]) - mercY(DALLAS[3])) * px;
    expect(Math.max(w / 640, h / 760)).toBeCloseTo(1, 6);
  });
  it("survives padding larger than the map", () => {
    expect(Number.isFinite(fitZoom(DALLAS, 200, 100, 300))).toBe(true);
  });
});

const BOTH = COVERS.mouse;
const BOTH_TOUCH = COVERS.touch;
const SEARCH_ONLY = { ...BOTH, legend: null };
const PHONE = COVERS.phone; // held upright: the search field from side to side
const NONE = { search: null, legend: null }; // held sideways: only buttons

describe("stateView", () => {
  const coast = { houston: [-95.37, 29.76], sabine: [-93.84, 29.68], galveston: [-94.72, 29.33], matagorda: [-95.98, 28.6], corpus: [-97.2, 27.6], brownsville: [-97.15, 25.96] };
  const northeast = { panhandle: [-100, 36.5], childress: [-100, 34.56], denison: [-96.55, 33.85], texarkana: [-94.05, 33.55] };
  /** Checks that the whole state is on the map and that nothing open covers its edges. */
  const expectClear = (width, height, covers) => {
    const view = stateView(width, height, covers);
    const [w, n] = project([TEXAS[0], TEXAS[3]], view, width, height);
    const [e, s] = project([TEXAS[2], TEXAS[1]], view, width, height);
    expect(Math.min(w, n, width - e, height - s)).toBeGreaterThanOrEqual(12);
    for (const [name, at] of Object.entries(coast)) {
      const [x, y] = project(at, view, width, height);
      expect(covers.legend !== null && x > width - 258 && y > height - covers.legend.height, `${name} is under the legend`).toBe(false);
    }
    for (const [name, at] of Object.entries(northeast)) {
      const [x, y] = project(at, view, width, height);
      expect(covers.search !== null && x > width - covers.search.width + 10 && y < covers.search.height - 10, `${name} is under the search box`).toBe(false);
    }
    return view;
  };
  it.each([
    [1040, 900], [880, 720], [966, 768], [1520, 1080], [2160, 1300], [700, 700],
    [480, 1180], [428, 954], [404, 1080], [361, 900], [620, 950], // tablets held upright, half of a large screen
  ])("shows all of Texas, clear of the search box and the legend, on a %i x %i map", (width, height) => {
    expectClear(width, height, BOTH);
  });
  it.each([
    [428, 1024], [450, 1133], [480, 1180], [494, 1194], [684, 1366], [664, 768], [820, 820], [834, 834], [1006, 1024],
  ])("does so on a %i x %i map on a tablet, where both are taller", (width, height) => {
    expectClear(width, height, BOTH_TOUCH);
  });
  it("uses the room it has in a window just too wide for the phone layout", () => {
    const { zoom } = expectClear(372, 1138, BOTH);
    expect(zoom).toBeGreaterThan(fitZoom(TEXAS, 372, 1138, 14) - 0.1);
  });
  it.each([[380, 800], [428, 730], [460, 770], [480, 730], [620, 640], [560, 600], [400, 620]])(
    "does so on a %i x %i map, half of a laptop's screen, where the legend is folded away", (width, height) => {
      const { zoom } = expectClear(width, height, SEARCH_ONLY);
      expect(zoom).toBeGreaterThan(fitZoom(TEXAS, width, height, 14) - 0.5);
    },
  );
  it("centers the state where both are folded away, as on a phone held sideways", () => {
    const view = expectClear(480, 360, NONE);
    const [w, n] = project([TEXAS[0], TEXAS[3]], view, 480, 360);
    const [e, s] = project([TEXAS[2], TEXAS[1]], view, 480, 360);
    expect(w).toBeCloseTo(480 - e, 3);
    expect(n).toBeCloseTo(360 - s, 3);
    expect(n).toBeCloseTo(14, 3);
  });
  it.each([[320, 330], [360, 400], [375, 414], [390, 523], [412, 567], [430, 578], [600, 595]])(
    "shows the state below the search field on a phone, on a %i x %i map", (width, height) => {
      const view = expectClear(width, height, PHONE);
      expect(project([TEXAS[0], TEXAS[3]], view, width, height)[1]).toBeGreaterThanOrEqual(PHONE.search.height);
      expect(view.zoom).toBeGreaterThan(fitZoom(TEXAS, width, height, 14) - 0.5);
    },
  );
  it("gives an answer for any size", () => {
    for (const covers of [BOTH, BOTH_TOUCH, SEARCH_ONLY, PHONE, NONE]) {
      for (const [w, h] of [[1, 1], [120, 60], [444, 390], [420, 1180], [5000, 400]]) {
        const { center, zoom } = stateView(w, h, covers);
        expect([...center, zoom].every(Number.isFinite)).toBe(true);
      }
    }
  });
});

describe("clearPadding", () => {
  const free = (p, w, h) => [w - p.left - p.right, h - p.top - p.bottom];
  const SIZES = [
    ...[[1040, 900], [880, 720], [1520, 1080], [900, 1200], [624, 768], [480, 1180], [428, 954], [361, 900], [620, 950]].map((s) => [...s, BOTH]),
    ...[[428, 1024], [480, 1180], [664, 768], [820, 820], [1006, 1024]].map((s) => [...s, BOTH_TOUCH]),
    ...[[380, 800], [428, 730], [620, 640]].map((s) => [...s, SEARCH_ONLY]),
  ];
  it("leaves room for the place on every common size", () => {
    for (const [w, h, covers] of [...SIZES, [360, 400, PHONE], [390, 523, PHONE], [504, 390, NONE]]) {
      const [fw, fh] = free(clearPadding(DALLAS, w, h, covers), w, h);
      expect(fw).toBeGreaterThan(200);
      expect(fh).toBeGreaterThan(200);
    }
  });
  it("goes beside or below the search box, never under it", () => {
    for (const [w, h, covers] of [...SIZES, [390, 523, PHONE]]) {
      const p = clearPadding(DALLAS, w, h, covers);
      expect(p.right >= covers.search.width || p.top >= covers.search.height, `${w} x ${h}`).toBe(true);
    }
  });
  it("goes beside or above the legend where that is open", () => {
    for (const [w, h, covers] of SIZES.filter((s) => s[2].legend)) {
      const p = clearPadding(DALLAS, w, h, covers);
      expect(p.right >= 258 || p.bottom >= covers.legend.inAlerts, `${w} x ${h}`).toBe(true);
    }
  });
});

describe("inClearView", () => {
  it("is false off screen, under the search box and under the legend", () => {
    expect(inClearView(500, 400, 1040, 900, BOTH)).toBe(true);
    expect(inClearView(-5, 400, 1040, 900, BOTH)).toBe(false);
    expect(inClearView(900, 60, 1040, 900, BOTH)).toBe(false);
    expect(inClearView(900, 800, 1040, 900, BOTH)).toBe(false);
    expect(inClearView(900, 800, 1040, 900, SEARCH_ONLY)).toBe(true);
    expect(inClearView(300, 60, 390, 523, NONE)).toBe(true);
    expect(inClearView(300, 60, 390, 523, PHONE)).toBe(false);
    expect(inClearView(300, 90, 390, 523, PHONE)).toBe(true);
  });
});

describe("keepOnTexas", () => {
  class LngLat { constructor(lng, lat) { this.lng = lng; this.lat = lat; } }
  const constrain = keepOnTexas(() => 4.5);
  it("brings the view back over Texas and inside the zoom limits", () => {
    const { center, zoom } = constrain(new LngLat(-70, 50), 2);
    expect(center.lng).toBeGreaterThan(-107.7);
    expect(center.lng).toBeLessThan(-92.5);
    expect(center.lat).toBeLessThan(37.3);
    expect(zoom).toBe(4.5);
    expect(constrain(new LngLat(-97, 32), 40).zoom).toBe(MAX_ZOOM);
  });
  it("leaves a view over Texas alone", () => {
    expect(constrain(new LngLat(-97.1, 32.2), 9)).toEqual({ center: new LngLat(-97.1, 32.2), zoom: 9 });
  });
  it("lets the whole state be seen at the lowest zoom", () => {
    for (const [w, h] of [[390, 523], [1040, 900], [2160, 1300]]) {
      expect(minZoomFor(w, h)).toBeLessThan(fitZoom(TEXAS, w, h, 24));
    }
  });
});

describe("flights", () => {
  it("take longer for farther places, within limits", () => {
    const from = { lng: -99, lat: 31.3, zoom: 5.5 };
    const near = flightMs({ lng: -96.8, lat: 32.8, zoom: 10 }, { lng: -96.81, lat: 32.79, zoom: 10 }, 1000);
    const far = flightMs(from, { lng: -96.8, lat: 32.8, zoom: 9.4 }, 1000);
    expect(near).toBeLessThan(700);
    expect(far).toBeGreaterThan(1200);
    expect(flightMs({ ...from, zoom: 3 }, { lng: -95, lat: 26, zoom: 14 }, 300)).toBeLessThanOrEqual(2600);
  });
  it("start and stop gently", () => {
    expect([easeInOut(0), easeInOut(0.5), easeInOut(1)]).toEqual([0, 0.5, 1]);
    expect(easeInOut(0.05)).toBeLessThan(0.01);
    expect(1 - easeInOut(0.95)).toBeLessThan(0.01);
  });
});
