/**
 * The area alerts cover: its shapes load once, on their own, because only the
 * Alerts tab needs them. Resolves with unpackArea()'s {bounds, outline, holes, zips}.
 */
import { unpackArea } from "./mapData.js";

let promise = null;

export function loadAlertsArea() {
  promise ??= import("../../data/alerts_area.json")
    .then((m) => unpackArea(m.default))
    .catch((e) => { promise = null; throw e; }); // a later call may try again
  return promise;
}

/** Called in a quiet moment, so that the Alerts tab opens without waiting for the shapes. */
export const preloadAlertsArea = () => loadAlertsArea().catch(() => {});

/** Calls `use(area)` once the shapes are here, trying again after failures. Returns a stop function. */
export function whenAlertsArea(use) {
  let stopped = false;
  let timer = 0;
  const load = (wait) => loadAlertsArea().then((area) => { if (!stopped) use(area); }, () => {
    if (!stopped) timer = setTimeout(() => load(Math.min(30000, wait * 2)), wait);
  });
  load(2000);
  return () => { stopped = true; clearTimeout(timer); };
}
