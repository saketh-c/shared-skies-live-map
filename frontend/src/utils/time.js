// es-MX, because Safari writes es-US dates in the English order ("dic 23").
const locale = (lang) => (lang === "es" ? "es-MX" : "en-US");

// Local clock time of an ISO timestamp, e.g. "2:53 PM"; null if unparseable.
export function localTime(iso, lang) {
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return null;
  return new Date(ts).toLocaleTimeString(locale(lang), {
    hour: "numeric",
    minute: "2-digit",
    hourCycle: "h12",
  });
}

// Date and time, for stamps that can be from yesterday.
export function localDateTime(iso, lang) {
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return null;
  return new Date(ts).toLocaleString(locale(lang), {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    hourCycle: "h12",
  });
}

// Clock time for a stamp from today, date and time otherwise.
export function localStamp(iso, lang, now = Date.now()) {
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return null;
  const sameDay = new Date(ts).toDateString() === new Date(now).toDateString();
  return sameDay ? localTime(iso, lang) : localDateTime(iso, lang);
}
