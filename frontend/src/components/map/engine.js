/**
 * Loads MapLibre GL JS, the engine that draws the map on the graphics chip.
 *
 * It is this site's own unmodified copy of the published file (version in the
 * path, license beside it), fetched on its own so the page's first script stays
 * small. index.html preloads the same address.
 */
export const ENGINE_SRC = "/vendor/maplibre-gl-5.24.2/maplibre-gl.js";
const LOAD_TIMEOUT_MS = 45000;

/**
 * Whether a drawing can be read back as it was drawn, which is how the engine
 * gets its letters. Firefox's strict fingerprinting protection (always on in Tor
 * Browser) returns noise, and every name on the map would be a striped bar. The
 * faint noise that other browsers add does no harm.
 */
function drawingsReadBack() {
  const c = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
  c.fillStyle = "#808080";
  c.fillRect(0, 0, 8, 8);
  return c.getImageData(0, 0, 8, 8).data.every((v, i) => i % 4 === 3 || Math.abs(v - 128) <= 16);
}

/**
 * Whether this browser can run the new map well: WebGL2 on a real graphics chip
 * (a browser that would only emulate it in software gets the classic map, which
 * is faster there), the built-in gzip reader the tract tiles need, and drawings
 * that read back.
 */
export function engineSupported({ allowSoftware = false } = {}) {
  if (typeof DecompressionStream !== "function" || typeof document === "undefined") return false;
  try {
    const gl = document.createElement("canvas")
      .getContext("webgl2", { failIfMajorPerformanceCaveat: !allowSoftware });
    if (!gl) return false;
    // Give the test context back; browsers allow only a few at a time.
    gl.getExtension("WEBGL_lose_context")?.loseContext();
    return drawingsReadBack();
  } catch (_) {
    return false;
  }
}

let loading = null;

/** Resolves with the maplibregl library; rejects if it cannot be loaded. */
export function loadEngine() {
  if (window.maplibregl?.Map) return Promise.resolve(window.maplibregl);
  loading ??= new Promise((resolve, reject) => {
    const script = document.createElement("script");
    const fail = (why) => {
      clearTimeout(timer);
      script.remove();
      loading = null; // a later call may try again
      reject(new Error(why));
    };
    const timer = setTimeout(() => fail("map engine timed out"), LOAD_TIMEOUT_MS);
    script.src = ENGINE_SRC;
    script.async = true;
    script.onload = () => {
      if (!window.maplibregl?.Map) { fail("map engine did not start"); return; }
      clearTimeout(timer);
      resolve(window.maplibregl);
    };
    script.onerror = () => fail("map engine did not load");
    document.head.appendChild(script);
  });
  return loading;
}
