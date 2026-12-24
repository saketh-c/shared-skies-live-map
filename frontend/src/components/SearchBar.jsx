import React, { useContext, useEffect, useMemo, useRef, useState } from "react";
import "./SearchBar.css";
import { LanguageContext } from "../App";
import { t } from "../i18n";
import { combine, locate, searchAround, searchFully, searchHere, wantsMore } from "../search/search.js";
import { loadPlaces } from "../search/texasPlaces.js";
import { plain } from "../search/words.js";
import { ClearIcon, BackIcon, PlaceIcon, SearchIcon } from "./SearchIcons.jsx";

const MAX_LETTERS = 100;
// Between two keys, before the place search is asked: a quick typist sends one request, not ten.
const PAUSE_MS = 140;
const RECENT = 5;
const EXACT = 88; // a score that only the full name of a place in the page's own list gets

/** What a result is called and what stands under it. */
function describe(place, lang) {
  const county = (name) => t(lang, "tooltip.county_name", name);
  const context = (place.context ?? "").replace(/^(.+) County$/, (_, name) => county(name));
  const kind = (key, where) => [t(lang, `search.kinds.${key}`), where].filter(Boolean).join(" · ");
  switch (place.kind) {
    case "county": return { name: county(place.name), detail: kind("county") };
    case "city":
    case "community": return { name: place.name, detail: kind(place.kind, county(place.county)) };
    case "zip": return { name: place.name, detail: kind("zip", place.city ?? county(place.county)) };
    case "tract": return { name: t(lang, "search.tract_name", place.name), detail: county(place.context) };
    case "coordinates": return { name: place.name, detail: kind("coordinates") };
    case "area":
    case "street": return { name: place.name, detail: kind(place.kind, context) };
    default: return { name: place.name, detail: context };
  }
}

const keyOf = (row) => [row.kind, row.id ?? row.geoid, row.name, row.county ?? row.context].join("|");

/** The name with the letters that were typed in bold. */
function Marked({ name, typed }) {
  const wanted = plain(typed).split(" ").filter(Boolean);
  return name.split(/([\s/-]+)/).map((part, i) => {
    const own = plain(part);
    const n = Math.max(0, ...wanted.filter((w) => own.startsWith(w)).map((w) => w.length));
    // Letters that plain() drops, such as the & of "A&M", make its count too short; then the whole part counts.
    const cut = n && own.length !== part.length ? part.length : n;
    return cut ? <React.Fragment key={i}><b>{part.slice(0, cut)}</b>{part.slice(cut)}</React.Fragment> : part;
  });
}

/**
 * The search box over the map: one field for addresses, cities, counties, ZIP
 * codes, places, census tracts and coordinates.
 *
 * onSearch({lat, lon, bounds?, geoid?, label}) goes to a place and answers "ok",
 * or "pending" while the map has no data yet. `near()` is the middle of the map
 * when it shows less than a region, or null. `shown`: the label of the place on
 * the map, if it came from here. `expanded`, `onClose`: small screens, where the
 * box opens over the whole screen.
 */
export default function SearchBar({
  onSearch, onClear, onClose, near, tracts, shown = null, predictionsReady = true, expanded = false,
}) {
  const { lang } = useContext(LanguageContext);
  const [text, setText] = useState("");
  const [typed, setTyped] = useState(false); // false: `text` is the name of a place that was picked
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(null); // the key of the row chosen with the arrow keys
  const [list, setList] = useState(null); // the Texas places, loaded when the box is first touched
  const [more, setMore] = useState(null); // the place search's last answer
  const [full, setFull] = useState(null); // {for, places}: a full search that found nothing exact
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(null); // {key, alert}
  const [recent, setRecent] = useState([]); // of this visit only; never stored
  const root = useRef(null);
  const input = useRef(null);
  const listBox = useRef(null);
  const turn = useRef(0); // counts what the visitor does, so that a slow answer to something earlier is dropped

  /** The Texas places, or null when they can't be had. */
  const getList = () => (list ? Promise.resolve(list) : loadPlaces().then((l) => { setList(l); return l; }, () => null));

  const query = typed ? text.trim() : "";
  const here = useMemo(() => (query ? searchHere(query, { list, tracts }) : []), [query, list, tracts]);
  const asks = query !== "" && wantsMore(query, here);
  const waiting = asks && more?.for !== query;

  useEffect(() => {
    if (!asks) return undefined;
    let current = true;
    const timer = setTimeout(async () => {
      let answer;
      try {
        answer = await searchAround(query, { list, near: near?.() });
      } catch {
        answer = { places: [], text: query, failed: true };
      }
      if (current) setMore({ for: query, ...answer });
    }, PAUSE_MS);
    return () => { current = false; clearTimeout(timer); };
    // Not again when the map moves: the list would change under the pointer.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, asks, list]);

  const exactly = full?.for === query && query !== "" ? full.places : null;
  const items = useMemo(() => {
    if (!query) return recent.filter((r) => r.label !== text);
    return exactly ?? combine(query, here, asks ? more : null, list);
  }, [query, text, recent, exactly, here, asks, more, list]);
  // The list can end with a full search for the typed words, when nothing found fits them.
  const offersFull = query.length > 2 && !waiting && !exactly && !items.some((p) => p.sure);
  const rows = offersFull ? [...items, { kind: "search" }] : items;
  const showing = open && (rows.length > 0 || (waiting && query.length > 2));
  // A row stays the chosen one when later answers move it.
  const activeRow = showing && active !== null ? rows.findIndex((row) => keyOf(row) === active) : -1;
  const heading = !query ? t(lang, "search.recent")
    : exactly ? t(lang, "search.not_exact")
      : asks && more?.for === query && more.text !== query && items.length ? t(lang, "search.showing_for", more.text) : null;

  // The "still loading" note is moot once predictions arrive and the app selects the place.
  useEffect(() => { if (predictionsReady) setNote((n) => (n?.key === "search.pending" ? null : n)); }, [predictionsReady]);

  const reset = () => {
    turn.current++;
    setText("");
    setTyped(false);
    setActive(null);
    setFull(null);
    setNote(null);
    setBusy(false);
  };
  // The place's name goes when its pin does: back to all of Texas, or a sensor picked in the list.
  useEffect(() => {
    if (!shown && !typed && text) { reset(); setOpen(false); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [shown]);

  // The list closes when anything else is touched or gets the keyboard focus.
  useEffect(() => {
    if (!open) return undefined;
    const leave = (e) => { if (!root.current?.contains(e.target)) { setOpen(false); setActive(null); } };
    document.addEventListener("pointerdown", leave);
    document.addEventListener("focusin", leave);
    return () => {
      document.removeEventListener("pointerdown", leave);
      document.removeEventListener("focusin", leave);
    };
  }, [open]);

  // On small screens the box fills the part of the screen that the keyboard leaves free.
  useEffect(() => {
    const view = window.visualViewport;
    if (!expanded || !view) return undefined;
    const fit = () => {
      root.current?.style.setProperty("--sheet-height", `${Math.round(view.height)}px`);
      root.current?.style.setProperty("--sheet-top", `${Math.round(view.offsetTop)}px`);
    };
    fit();
    view.addEventListener("resize", fit);
    view.addEventListener("scroll", fit);
    return () => {
      view.removeEventListener("resize", fit);
      view.removeEventListener("scroll", fit);
    };
  }, [expanded]);

  const fail = (key) => { setBusy(false); setNote({ key, alert: true }); };

  const pick = async (place) => {
    const mine = ++turn.current;
    const { name, detail } = describe(place, lang);
    const label = place.kind === "address" && detail ? `${name}, ${detail}` : name;
    setText(label);
    setTyped(false);
    setOpen(false);
    setActive(null);
    setFull(null);
    setNote(null);
    if (place.outside) return fail("search.errors.outside");
    let at = place;
    if (at.lat == null) {
      setBusy(true);
      at = await locate(place, { lang }).catch(() => null);
      if (mine !== turn.current) return undefined;
      if (!at) return fail("search.errors.failed");
    }
    setBusy(false);
    const { lat, lon, bounds, geoid } = at;
    const kept = { ...at, label };
    setRecent((all) => [kept, ...all.filter((r) => r.label !== label)].slice(0, RECENT));
    if (onSearch({ lat, lon, bounds, geoid, label }) === "pending") setNote({ key: "search.pending" });
    // A finger is done with the keyboard; with a real one, the next search is typed over this one.
    if (window.matchMedia?.("(pointer: coarse)").matches) input.current?.blur();
    else if (expanded) onClose?.();
    else requestAnimationFrame(() => { if (document.activeElement === input.current) input.current.select(); });
    return undefined;
  };

  // Enter: the first suggestion if it fits, or else a full search.
  const go = async (always = false) => {
    if (!query) {
      if (!text) { setNote({ key: "search.errors.empty", alert: true }); input.current?.focus(); }
      return;
    }
    const mine = ++turn.current;
    setNote(null);
    let best = items;
    let places = list;
    if (waiting || !list) {
      setBusy(true);
      places = await getList();
      if (mine !== turn.current) return;
      const own = searchHere(query, { list: places, tracts });
      // The exact name of a city, a county or a ZIP code needs no place search.
      if (own[0]?.sure && own[0].score >= EXACT) { pick(own[0]); return; }
      const answer = wantsMore(query, own) ? await searchAround(query, { list: places, near: near?.() }).catch(() => null) : null;
      if (mine !== turn.current) return;
      if (answer) setMore({ for: query, ...answer });
      best = combine(query, own, answer && { for: query, ...answer }, places);
    }
    if (!always && best[0]?.sure) { pick(best[0]); return; }
    setBusy(true);
    try {
      const found = await searchFully(query, { list: places, lang });
      if (mine !== turn.current) return;
      if (found[0]?.sure) { pick(found[0]); return; }
      setBusy(false);
      if (!found.length && !best.length) { setOpen(false); fail("search.errors.not_found"); return; }
      setFull({ for: query, places: found.length ? found : best });
      setActive(null);
      setOpen(true);
    } catch {
      if (mine !== turn.current) return;
      fail(best.length ? "search.errors.not_found" : "search.errors.failed");
    }
  };

  const choose = (row) => (row.kind === "search" ? go(true) : pick(row));

  const onKeyDown = (e) => {
    if (e.nativeEvent.isComposing) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      setOpen(true);
      const n = rows.length;
      if (!n) return;
      // Past either end lies the field itself, with what was typed.
      const next = e.key === "ArrowDown" ? (activeRow + 2) % (n + 1) - 1 : (activeRow < 0 ? n : activeRow) - 1;
      setActive(next < 0 ? null : keyOf(rows[next]));
      listBox.current?.children[next]?.scrollIntoView({ block: "nearest" });
    } else if (e.key === "Enter" && activeRow >= 0) {
      e.preventDefault();
      choose(rows[activeRow]);
    } else if (e.key === "Escape" && !expanded) {
      if (showing) setOpen(false);
      else if (text) { reset(); onClear?.(); }
      setActive(null);
    }
  };

  const onType = (e) => {
    turn.current++;
    getList();
    setText(e.target.value);
    setTyped(true);
    setOpen(true);
    setActive(null);
    setFull(null);
    setNote(null);
    setBusy(false);
  };

  return (
    <form
      ref={root}
      className={`search-bar${showing ? " is-open" : ""}`}
      role="search"
      noValidate
      onSubmit={(e) => { e.preventDefault(); go(); }}
      onPointerEnter={getList}
    >
      <div className="search-field">
        <button type="button" className="search-back" aria-label={t(lang, "search.close")} onClick={onClose}><BackIcon /></button>
        <button type="submit" className="search-go" aria-label={t(lang, "search.go")} aria-busy={busy || undefined}>
          {busy ? <span className="search-spinner" /> : <SearchIcon />}
        </button>
        <input
          ref={input}
          type="text"
          value={text}
          maxLength={MAX_LETTERS}
          placeholder={t(lang, "search.placeholder")}
          aria-label={t(lang, "search.label")}
          onChange={onType}
          onFocus={() => { getList(); setOpen(true); }}
          onClick={(e) => { setOpen(true); if (!typed) e.target.select(); }}
          onKeyDown={onKeyDown}
          autoComplete="off"
          autoCorrect="off"
          autoCapitalize="words"
          spellCheck={false}
          enterKeyHint="search"
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={showing}
          aria-controls="search-list"
          aria-activedescendant={activeRow >= 0 ? `search-row-${activeRow}` : undefined}
        />
        {text !== "" && (
          <button
            type="button"
            className="search-clear"
            aria-label={t(lang, "search.clear")}
            onClick={() => { reset(); onClear?.(); input.current?.focus(); }}
          >
            <ClearIcon />
          </button>
        )}
      </div>

      {note && (
        <p className={`search-note${note.alert ? " is-alert" : ""}`} role={note.alert ? "alert" : "status"}>{t(lang, note.key)}</p>
      )}

      <div className="search-results" hidden={!showing}>
        {heading && <p className="search-heading">{heading}</p>}
        <ul ref={listBox} id="search-list" role="listbox" aria-label={t(lang, "search.results")}>
          {showing && rows.map((row, i) => {
            const { name, detail } = row.kind === "search" ? { name: t(lang, "search.search_for", query) } : describe(row, lang);
            return (
              <li
                key={keyOf(row)}
                id={`search-row-${i}`}
                role="option"
                aria-selected={i === activeRow}
                className={`search-row${i === activeRow ? " is-active" : ""}`}
                onMouseDown={(e) => e.preventDefault()} // keeps the focus in the field
                onClick={() => choose(row)}
              >
                <PlaceIcon kind={query ? row.kind : "recent"} />
                <span className="search-row-text">
                  <span className="search-row-name">{row.kind === "search" ? name : <Marked name={name} typed={more?.for === query ? more.text : query} />}</span>
                  {detail && <span className="search-row-detail">{detail}</span>}
                </span>
              </li>
            );
          })}
        </ul>
        {rows.length === 0 && <p className="search-heading">{t(lang, "search.searching")}</p>}
      </div>
      <p className="search-hint">{t(lang, "search.hint")}</p>
      <span className="search-count" role="status">{showing && query && !waiting ? t(lang, "search.count", items.length) : ""}</span>
    </form>
  );
}
