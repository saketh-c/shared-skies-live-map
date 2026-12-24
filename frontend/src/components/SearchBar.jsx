import React, { useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import "./SearchBar.css";
import { LanguageContext } from "../App";
import { t } from "../i18n";
import { combine, locate, searchAround, searchFully, searchHere, wantsMore } from "../search/search.js";
import { loadPlaces } from "../search/texasPlaces.js";
import { plain } from "../search/words.js";
import { ignoreNextPress } from "../utils/ignoreNextPress.js";
import { ClearIcon, BackIcon, PlaceIcon, SearchIcon } from "./SearchIcons.jsx";

const MAX_LETTERS = 100;
// The place search is asked when the typing pauses, and in between when the last time was a while ago: results come
// while someone types, without a request for every key. Each one uses up a little of the monthly allowance.
const PAUSE_MS = 280;
const APART_MS = 600;
const EVERY_MS = 1000;
const AT_ONCE_MS = 40;
const LIST_PATIENCE_MS = 8000;
const RECENT = 5;
const SWAPPED_MS = 300; // after another result has taken a row, a press there was still meant for the one before

/** What a result is called, what stands under it, and for a mere place the city it is in. */
function describe(place, lang) {
  const county = (name) => t(lang, "tooltip.county_name", name);
  const context = (place.context ?? "").replace(/^(.+) County$/, (_, name) => county(name));
  const kind = (key, where) => [t(lang, `search.kinds.${key}`), where].filter(Boolean).join(" · ");
  switch (place.kind) {
    case "county": return { name: county(place.name), detail: kind("county") };
    case "city":
    case "community": return { name: place.name, detail: kind(place.kind, place.county && county(place.county)) };
    case "zip": return { name: place.name, detail: kind("zip", place.city ?? county(place.county)) };
    case "tract": return { name: t(lang, "search.tract_name", place.name), detail: context };
    case "coordinates": return { name: place.name, detail: kind("coordinates") };
    case "elsewhere": return { name: place.name, detail: kind("elsewhere", context) };
    case "area":
    case "street": return { name: place.name, detail: kind(place.kind, context), where: context };
    default: return { name: place.name, detail: context, where: context };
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
  onSearch, onClear, onClose, near, tracts, shown = null, picks = null, predictionsReady = true, expanded = false,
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
  const picked = useRef(null); // the place whose name is in the field
  const clicks = useRef(0); // into the field since then: the first selects the name, the next one places the caret
  const left = useRef(false); // for another window or tab, with the focus in the field
  const drawn = useRef({ rows: [], heading: false }); // for each row {key, since}, and whether there was a heading above them
  const lastAsked = useRef(0);

  /** The Texas places, or null when they can't be had, or not soon. */
  const getList = () => (list ? Promise.resolve(list) : Promise.race([
    loadPlaces().then((l) => { setList(l); return l; }, () => null), new Promise((done) => { setTimeout(done, LIST_PATIENCE_MS, null); }),
  ]));

  const query = typed ? text.trim() : "";
  const here = useMemo(() => (query ? searchHere(query, { list, tracts }) : []), [query, list, tracts]);
  const asks = query !== "" && wantsMore(query, here);
  const waiting = asks && more?.for !== query;

  useEffect(() => {
    if (!asks) return undefined;
    let current = true;
    const since = Date.now() - lastAsked.current;
    const timer = setTimeout(async () => {
      lastAsked.current = Date.now();
      let answer;
      try {
        answer = await searchAround(query, { list, near: near?.(), still: () => current });
      } catch {
        answer = { places: [], text: query, failed: true };
      }
      if (current) setMore({ for: query, ...answer });
    }, since > EVERY_MS ? AT_ONCE_MS : Math.max(PAUSE_MS, APART_MS - since));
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
      : asks && more?.for === query && more.respelled && items.length ? t(lang, "search.showing_for", more.respelled) : null;

  useLayoutEffect(() => {
    const { rows: before, heading: hadHeading } = drawn.current;
    const same = !!heading === hadHeading; // or else all rows have moved
    drawn.current = {
      heading: !!heading,
      rows: showing ? rows.map(keyOf).map((key, i) => (
        same && before[i]?.key === key ? before[i] : { key, since: before[i] ? Date.now() : 0 }
      )) : [],
    };
  }, [showing, rows, heading]);

  // The "still loading" note is moot once predictions arrive and the app selects the place.
  useEffect(() => { if (predictionsReady) setNote((n) => (n?.key === "search.pending" ? null : n)); }, [predictionsReady]);

  /** Whatever is on its way will not be shown any more; the name of a place that never arrived counts as typed. */
  const cancel = () => {
    turn.current++;
    if (busy) { setTyped(true); setBusy(false); }
  };
  const reset = () => {
    cancel();
    setText("");
    setTyped(false);
    setActive(null);
    setFull(null);
    setNote(null);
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

  // What the visitor does last counts: closing the box, or touching anything else, drops a place still on its way.
  useEffect(() => { if (!expanded) cancel(); }, [expanded]);
  useEffect(() => {
    if (!busy) return undefined;
    const leave = (e) => { if (!root.current?.contains(e.target)) cancel(); };
    document.addEventListener("pointerdown", leave);
    return () => document.removeEventListener("pointerdown", leave);
  }, [busy]);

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

  /** Marks the name in the field once it is drawn, which can take a few frames, unless something was typed by then. */
  const selectSoon = (name, frames = 9) => requestAnimationFrame(() => {
    if (!input.current || document.activeElement !== input.current) return;
    if (input.current.value === name) input.current.select();
    else if (frames) selectSoon(name, frames - 1);
  });

  const pick = async (place) => {
    const mine = ++turn.current;
    const { name, where } = describe(place, lang);
    // There is a Memorial Park in many cities; the Houston Zoo says itself where it is.
    const label = place.label ?? (where && !plain(name).includes(plain(where)) ? `${name}, ${where}` : name);
    picked.current = place;
    clicks.current = 0;
    setText(label);
    setTyped(false);
    setOpen(false);
    setActive(null);
    setFull(null);
    setNote(null);
    // With a keyboard the next search is typed over this one; a finger is done with it.
    const byTouch = expanded || window.matchMedia?.("(pointer: coarse)").matches;
    if (!byTouch) selectSoon(label);
    if (place.outside) return fail("search.errors.outside");
    let at = place;
    if (at.lat == null) {
      setBusy(true);
      const before = picks?.current;
      at = await locate(place, { lang }).catch(() => null);
      if (mine !== turn.current) return undefined;
      if (before !== picks?.current) { setBusy(false); setTyped(true); return undefined; }
      if (!at) return fail("search.errors.failed");
    }
    setBusy(false);
    const { lat, lon, bounds, geoid } = at;
    const kept = { ...at, label };
    setRecent((all) => [kept, ...all.filter((r) => keyOf(r) !== keyOf(kept))].slice(0, RECENT));
    if (onSearch({ lat, lon, bounds, geoid, label }) === "pending") setNote({ key: "search.pending" });
    if (expanded) onClose?.();
    else if (byTouch) input.current?.blur();
    return undefined;
  };

  // Enter: the first suggestion if it fits, or else a full search.
  const go = async (always = false) => {
    if (!query) {
      if (typed || !text) { setNote({ key: "search.errors.empty", alert: true }); input.current?.focus(); }
      else if (picked.current) pick(picked.current); // once more: the map was moved, or the connection was down
      return;
    }
    const mine = ++turn.current;
    setNote(null);
    let best = items;
    let places = list;
    let answered = !(more?.for === query && more.failed); // by the place search
    if (waiting || !list) {
      setBusy(true);
      places = await getList();
      if (mine !== turn.current) return;
      const own = searchHere(query, { list: places, tracts });
      // The whole name of a place in the page's own list needs no place search. For a part of one it may have something
      // better, and Enter should go to the same place however soon it is pressed.
      if (own[0]?.sure && own[0].exact && own[0].whole !== false) { pick(own[0]); return; }
      const wanted = wantsMore(query, own);
      const answer = wanted ? await searchAround(query, { list: places, near: near?.(), still: () => mine === turn.current }).catch(() => null) : null;
      if (mine !== turn.current) return;
      answered = !wanted || !!answer;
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
      // What was there stays, since a full search is not always wiser.
      const had = new Set(best.map(keyOf));
      setFull({ for: query, places: [...best, ...found.filter((p) => !had.has(keyOf(p)))].sort((a, b) => b.score - a.score).slice(0, 7) });
      setActive(null);
      setOpen(true);
    } catch {
      if (mine !== turn.current) return;
      if (!best.length || !answered) { fail("search.errors.failed"); return; } // nobody could be asked
      setBusy(false);
      setFull({ for: query, places: best });
      setOpen(true);
    }
  };

  const choose = (row) => (row.kind === "search" ? go(true) : pick(row));
  const press = (e, row, i) => {
    if (Date.now() - drawn.current.rows[i]?.since < SWAPPED_MS) return;
    choose(row);
    if (e.detail) ignoreNextPress();
  };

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
      else if (text && !busy) { reset(); onClear?.(); }
      if (busy) cancel();
      setActive(null);
    } else if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) setActive(null); // back in the text
  };

  const onClick = ({ target }) => {
    setOpen(true);
    if (typed || clicks.current++) return;
    // Unless a part of it was marked. A frame later, since browsers place the caret after a click on marked text.
    const marked = target.selectionEnd - target.selectionStart;
    if (!marked || marked === text.length) selectSoon(text);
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
    if (listBox.current) listBox.current.parentElement.scrollTop = 0; // the best match is at the top again
    if (!e.target.value) onClear?.(); // like the x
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
        <button type="button" className="search-back" aria-label={t(lang, "search.close")} onClick={(e) => { onClose(); if (e.detail) ignoreNextPress(); }}><BackIcon /></button>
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
          onFocus={() => { getList(); if (!left.current) setOpen(true); left.current = false; }}
          onBlur={() => { clicks.current = 0; left.current = document.activeElement === input.current; }}
          onClick={onClick}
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

      {/* A press in the list, but not on its scroll bar, leaves the focus in the field. */}
      <div className="search-results" hidden={!showing} tabIndex={-1} onMouseDown={(e) => { if (e.target !== e.currentTarget) e.preventDefault(); }}>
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
                onClick={(e) => press(e, row, i)}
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
      {!text && <p className="search-hint">{t(lang, "search.hint")}</p>}
      <span className="search-count" role="status">
        {busy ? t(lang, "search.searching") : showing && !waiting ? [heading, t(lang, "search.count", rows.length)].filter(Boolean).join(" ") : ""}
      </span>
    </form>
  );
}
