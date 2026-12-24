/**
 * Tract colors as MapLibre expressions, worked out in the engine's background
 * thread, so new predictions never stall the map.
 */
export const NO_DATA_COLOR = "#2d3436";

const state = (name) => ["boolean", ["feature-state", name], false];
/** How strongly a tract covers the basemap: selected, under the pointer, at rest. */
export const TRACT_STRENGTH = ["case", state("selected"), 0.95, state("hover"), 0.92, 0.7];

/**
 * The fill of the tracts: their colors, with TRACT_STRENGTH as the alpha. It is
 * not in fill-opacity, which stays one number for all: the engine can fade only
 * that, and while it changes from a number to a rule all tracts vanish for a moment.
 */
export function tractFill(predictions) {
  const color = tractColorExpression(predictions);
  if (typeof color === "string") return color;
  const channel = (i) => ["at", i, ["var", "rgba"]];
  return ["let", "rgba", ["to-rgba", color], ["rgba", channel(0), channel(1), channel(2), TRACT_STRENGTH]];
}

/** Tract id -> the color the backend gave its PM2.5 estimate. */
export function tractColorExpression(predictions) {
  const byColor = new Map();
  const seen = new Set(); // the engine rejects an id listed twice
  for (const p of predictions ?? []) {
    const id = Number(p?.geoid);
    if (!Number.isSafeInteger(id) || id <= 0 || typeof p.color !== "string" || seen.has(id)) continue;
    seen.add(id);
    const ids = byColor.get(p.color);
    if (ids) ids.push(id); else byColor.set(p.color, [id]);
  }
  if (!byColor.size) return NO_DATA_COLOR;
  const branches = [];
  for (const [color, ids] of byColor) branches.push(ids, color);
  return ["match", ["id"], ...branches, NO_DATA_COLOR];
}
