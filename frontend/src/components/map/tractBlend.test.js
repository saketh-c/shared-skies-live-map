import { describe, expect, it, vi } from "vitest";
import { blendTracts, blurTaps, slowWatch, softness } from "./tractBlend.js";
import { mapStyle } from "./mapStyle.js";
import { NO_DATA_COLOR, TRACT_STRENGTH } from "./tractColors.js";
import source from "./tractBlend.js?raw";

describe("softness", () => {
  it("grows with the zoom, without a jump, and stays slight", () => {
    let last = softness(3);
    for (let z = 3; z <= 18; z += 0.05) {
      const s = softness(z);
      expect(s).toBeGreaterThanOrEqual(last);
      expect(s - last).toBeLessThan(0.1);
      last = s;
    }
    expect(softness(3)).toBeGreaterThan(1);
    expect(softness(18)).toBeLessThanOrEqual(8);
  });
});

describe("blurTaps", () => {
  it.each([0.45, 1, 1.6, 3.6, 4, 9])("keeps the brightness at %s", (sigma) => {
    const taps = blurTaps(sigma);
    expect(taps.reduce((sum, [d, w]) => sum + (d ? 2 * w : w), 0)).toBeCloseTo(1, 10);
    expect(taps.length).toBeLessThanOrEqual(7);
    expect(taps.every(([d, w], i) => w > 0 && (i === 0 ? d === 0 : d > taps[i - 1][0]))).toBe(true);
  });

  it.each([1, 1.6, 2.5, 3.6, 4])("spreads by %s pixels", (sigma) => {
    // The spread of the pixels read, each sample counted as the two pixels it lies between.
    const variance = blurTaps(sigma).reduce((sum, [d, w]) => {
      const lower = Math.floor(d);
      const part = d - lower;
      return sum + (d ? 2 * w * ((1 - part) * lower ** 2 + part * (lower + 1) ** 2) : 0);
    }, 0);
    expect(Math.sqrt(variance) / sigma).toBeGreaterThan(0.93);
    expect(Math.sqrt(variance) / sigma).toBeLessThan(1.02);
  });
});

describe("slowWatch", () => {
  const run = (ms, pictures) => {
    const isSlow = slowWatch();
    return Array.from({ length: pictures }, (_, i) => isSlow(ms(i))).some(Boolean);
  };
  it("notices a map that crawls", () => expect(run(() => 60, 60)).toBe(true));
  it("does not judge from a few pictures", () => expect(run(() => 60, 30)).toBe(false));
  it("is content with 30 pictures a second, a phone's power saving", () => expect(run(() => 33.4, 600)).toBe(false));
  it("forgives single hiccups", () => expect(run((i) => (i % 5 ? 16.7 : 200), 600)).toBe(false));
});

/** A map that only keeps its list of layers. */
function fakeMap({ webgl2 = true, alpha = true, moving = false, width = 800, css = 400 } = {}) {
  const layers = mapStyle({ lang: "en", tractColor: NO_DATA_COLOR }).layers.map((l) => l.id);
  const added = {};
  const put = (id, before) => layers.splice(before ? layers.indexOf(before) : layers.length, 0, id);
  const drop = (id) => layers.splice(layers.indexOf(id), 1);
  const listeners = [];
  return {
    layers, added, listeners, style: {},
    getCanvas: () => ({
      width, style: { width: `${css}px` },
      getContext: (type) => (type === "webgl2" && webgl2 ? { getContextAttributes: () => ({ alpha }) } : null),
    }),
    getCanvasContainer: () => ({ addEventListener: (...args) => listeners.push(args) }),
    getLayersOrder: () => [...layers],
    addLayer: (layer, before) => { added[layer.id] = layer; put(layer.id, before); },
    moveLayer: (id, before) => { if (id !== before) { drop(id); put(id, before); } },
    removeLayer: (id) => { drop(id); added[id].onRemove?.(); },
    getPaintProperty: () => 1, getZoom: () => 8, getPixelRatio: () => 2, isMoving: () => moving,
  };
}

/** A graphics context that agrees to everything, but for the given functions. */
const fakeGl = (more = {}) => new Proxy({ drawingBufferWidth: 800, drawingBufferHeight: 600, ...more }, {
  get: (known, name) => known[name] ?? (/^[A-Z]/.test(name) ? 1 : (...args) => ({
    isContextLost: false, getError: 0, getProgramParameter: 1, checkFramebufferStatus: 1, getActiveUniform: { name: `u${args[1]}` },
  })[name] ?? {}),
});

describe("blendTracts", () => {
  it("draws the tracts first and lays them where they were, above the roads", () => {
    const map = fakeMap();
    const before = [...map.layers];
    blendTracts(map);
    expect(map.layers.slice(0, 3)).toEqual(["tract-fill", "tract-blend-take", before[0]]);
    const show = map.layers.indexOf("tract-blend-show");
    expect(map.layers[show + 1]).toBe(before[before.indexOf("tract-fill") + 1]);
    expect(map.layers[show - 1]).toBe(before[before.indexOf("tract-fill") - 1]);
    expect(map.added["tract-blend-take"].renderingMode).toBe("3d"); // or land and water would cover the tracts
    expect(map.layers.filter((id) => !id.startsWith("tract-blend"))).toHaveLength(before.length);
  });

  it("puts everything back before the engine saves its style for a lost graphics context, and can start again", () => {
    const map = fakeMap();
    const before = [...map.layers];
    blendTracts(map);
    const [type, lost, options] = map.listeners[0];
    expect([type, options]).toEqual(["webglcontextlost", { capture: true, once: true }]);
    lost();
    expect(map.layers).toEqual(before);
    lost(); // a second call changes nothing
    expect(map.layers).toEqual(before);
    blendTracts(map);
    expect(map.layers[0]).toBe("tract-fill");
  });

  it("leaves a map alone that it cannot draw on, or that is gone", () => {
    for (const map of [fakeMap({ webgl2: false }), fakeMap({ alpha: false })]) {
      const before = [...map.layers];
      blendTracts(map);
      expect(map.layers).toEqual(before);
    }
    const map = fakeMap();
    blendTracts(map);
    const during = [...map.layers];
    map.style = undefined;
    map.listeners[0][1]();
    expect(map.layers).toEqual(during);
  });

  it("gives up quietly, for the plain map, if the drawing fails", () => {
    vi.useFakeTimers();
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const map = fakeMap();
    const before = [...map.layers];
    blendTracts(map);
    const broken = { isContextLost: () => false, createProgram: () => { throw new Error("no memory"); } };
    expect(() => map.added["tract-blend-take"].render(broken)).not.toThrow();
    expect(() => map.added["tract-blend-show"].render(broken)).not.toThrow();
    expect(map.layers).not.toEqual(before); // not in the middle of a picture
    vi.runAllTimers();
    expect(map.layers).toEqual(before);
    expect(warn).toHaveBeenCalledTimes(1);
    warn.mockRestore();
    vi.useRealTimers();
  });

  it("counts in the pixels the canvas really has, which are fewer than asked for on a very large map", () => {
    const widths = (css) => {
      const map = fakeMap({ css }); // 800 pixels wide, and twice as many as CSS pixels were asked for
      const made = [];
      blendTracts(map);
      map.added["tract-blend-take"].render(fakeGl({ texImage2D: (...args) => made.push(args[3]) }));
      return made;
    };
    expect(widths(400)).toEqual([800, 400, 400]); // the copy, and two small images with a pixel per CSS pixel
    expect(widths(700)).toEqual([800, 800, 800]);
  });

  it("asks once whether the graphics chip refused something, and then gives up as well", () => {
    vi.useFakeTimers();
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    for (const [refused, layer] of [["blitFramebuffer", "tract-blend-take"], ["drawArrays", "tract-blend-show"]]) {
      const map = fakeMap();
      const before = [...map.layers];
      blendTracts(map);
      let errors = [1280]; // left behind by the engine: not ours
      let asked = 0;
      let refuse = false;
      const gl = fakeGl({ getError: () => { asked++; return errors.pop() ?? 0; }, [refused]: () => { if (refuse) errors = [1282]; } });
      const picture = () => ["tract-blend-take", "tract-blend-show"].forEach((id) => { refuse = id === layer; map.added[id].render(gl); });
      picture();
      vi.runAllTimers();
      expect(map.layers).toEqual(before);
      expect(warn).toHaveBeenLastCalledWith(expect.any(String), "graphics error 1282");

      const fine = fakeMap();
      blendTracts(fine);
      const good = fakeGl({ getError: () => { asked++; return 0; } });
      asked = 0;
      for (let i = 0; i < 5; i++) Object.values(fine.added).reverse().forEach((l) => l.render(good));
      vi.runAllTimers();
      expect(fine.layers.length).toBeGreaterThan(before.length);
      expect(asked).toBe(4); // before and after each of the two, in the first picture only
    }
    warn.mockRestore();
    vi.useRealTimers();
  });

  it("waits for the engine when the graphics context was lost in the middle of a picture", () => {
    vi.useFakeTimers();
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const map = fakeMap();
    blendTracts(map);
    const during = [...map.layers];
    map.added["tract-blend-take"].render({ isContextLost: () => true, createProgram: () => { throw new Error("lost"); } });
    vi.runAllTimers();
    expect(map.layers).toEqual(during);
    expect(warn).not.toHaveBeenCalled();
    warn.mockRestore();
    vi.useRealTimers();
  });

  it("steps aside on a slow device for as long as the page is open, and never because a visitor moves the map slowly", async () => {
    vi.resetModules();
    const page = await import("./tractBlend.js");
    const gl = fakeGl();
    let now = 0;
    const waiting = [];
    vi.stubGlobal("requestAnimationFrame", (fn) => waiting.push(fn));
    vi.spyOn(performance, "now").mockImplementation(() => now);
    /** 100 pictures; `ready`: ms until the browser could draw the next one, `next`: until the map does. */
    const keepsIt = (ready, next, moving = true) => {
      const map = fakeMap({ moving });
      const before = [...map.layers];
      page.blendTracts(map);
      for (let i = 0; i < 100 && map.layers.length > before.length; i++) {
        map.added["tract-blend-take"].render(gl);
        now += ready;
        waiting.splice(0).forEach((fn) => fn());
        now += next - ready;
      }
      if (map.layers.length === before.length) expect(map.layers).toEqual(before);
      return map.layers.length > before.length;
    };
    expect(keepsIt(16.7, 16.7)).toBe(true);
    expect(keepsIt(16.7, 250)).toBe(true); // a slow hand
    expect(keepsIt(80, 80, false)).toBe(true); // at rest, a color fading in
    expect(keepsIt(80, 80)).toBe(false);
    expect(keepsIt(16.7, 16.7)).toBe(false); // the next map on the same page
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("tells a picked tract from one at rest by its strength", () => {
    const picked = Number(source.match(/const PICKED = ([\d.]+)/)[1]);
    const [, , selected, , hover, rest] = TRACT_STRENGTH;
    expect(rest).toBeLessThan(picked);
    expect(Math.min(selected, hover)).toBeGreaterThan(picked);
  });
});
