/**
 * Coordinates typed or pasted into the search box: "30.2672, -97.7431",
 * "30.2672° N, 97.7431° W", 30°16'02"N 97°44'35"W, also longitude first.
 */

const DEGREES = String.raw`(\d{1,3}(?:[.,]\d+)?)\s*[°\u00ba]?\s*(?:(\d{1,2}(?:\.\d+)?)\s*['\u2032\u2019]\s*)?(?:(\d{1,2}(?:\.\d+)?)\s*(?:"|\u2033|\u201d|'')\s*)?`;
const ONE = String.raw`(?:lat(?:itude)?|lon(?:gitude)?|lng)?\s*[:=]?\s*([NSEWO])?\s*([-\u2212+])?\s*${DEGREES}([NSEWO])?`;
const PAIR = new RegExp(`^[([]?\\s*${ONE}\\s*[,;/ ]\\s*${ONE}\\s*[)\\]]?$`, "i");

function degrees([before, sign, d, m, s, after]) {
  const side = (before ?? after ?? "").toUpperCase();
  const size = Number(d.replace(",", ".")) + Number(m ?? 0) / 60 + Number(s ?? 0) / 3600;
  const negative = (sign && sign !== "+") || side === "S" || side === "W" || side === "O"; // O: "oeste"
  return { value: negative ? -size : size, side, measured: /[.,]/.test(d) || m != null || (!!sign && sign !== "+") };
}

/** {lat, lon}, or null when the text is something else. */
export function parseCoordinates(text) {
  const match = PAIR.exec(text.trim().replace(/\s+/g, " "));
  if (!match) return null;
  const a = degrees(match.slice(1, 7));
  const b = degrees(match.slice(7, 13));
  // Bare whole numbers are more likely part of an address: "101 W 34" is on the way to 101 West 34th Street.
  if (!a.measured && !b.measured && !(a.side && b.side)) return null;
  const isLon = (v) => /[EWO]/.test(v.side) || (!v.side && Math.abs(v.value) > 90);
  let [lat, lon] = isLon(a) || /[NS]/.test(b.side) ? [b.value, a.value] : [a.value, b.value];
  // Longitude first, without anything that says so: Texas lies at 26 to 36 north, 93 to 107 west.
  if (Math.abs(lat) > 90) return null;
  if (Math.abs(lon) > 180) return null;
  // The minus sign is often left out; nowhere else would the pair mean Texas.
  if (lat > 25 && lat < 37 && lon > 93 && lon < 107) lon = -lon;
  return { lat, lon };
}

/** The way the search box writes them. */
export const showCoordinates = ({ lat, lon }) => `${Number(lat.toFixed(5))}, ${Number(lon.toFixed(5))}`;
