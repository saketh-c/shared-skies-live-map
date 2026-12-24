/**
 * For a moment, nothing on the page can be pressed. Used when a press closes or
 * opens something large: the second click of a double click would land on what
 * lies under it.
 */
const EVENTS = ["pointerdown", "pointerup", "pointercancel", "mousedown", "mouseup", "touchstart", "touchend", "click", "dblclick"];
const OPTIONS = { capture: true, passive: false };

// The time that Windows allows for a double click; a double tap is quicker.
const doublePress = () => (window.matchMedia?.("(pointer: coarse)").matches ? 350 : 500);

export function ignoreNextPress(ms = doublePress()) {
  let over = false;
  let pressed = false; // a press that began in time is ignored to its end
  const end = () => EVENTS.forEach((type) => window.removeEventListener(type, stop, OPTIONS));
  const stop = (e) => {
    if (e.type === "click" && !e.detail) return; // from the keyboard: Enter in a form clicks its button
    e.stopPropagation();
    if (e.cancelable) e.preventDefault();
    if (e.type === "pointerdown") pressed = true;
    else if (e.type === "pointerup" || e.type === "pointercancel") {
      setTimeout(() => { pressed = false; if (over) end(); }); // its click comes first
    }
  };
  EVENTS.forEach((type) => window.addEventListener(type, stop, OPTIONS));
  setTimeout(() => { over = true; if (!pressed) end(); }, ms);
  setTimeout(end, 4 * ms); // whatever happened
}
