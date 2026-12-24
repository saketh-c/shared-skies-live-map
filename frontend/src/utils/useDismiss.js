/**
 * Closes a box that lies over the map when anything outside it is touched or
 * gets the keyboard focus, or with Escape, which gives that back to its button.
 * box, button: selectors. close: a state setter, called with false.
 */
import { useEffect } from "react";
import { flushSync } from "react-dom";

export function useDismiss(open, box, button, close) {
  useEffect(() => {
    if (!open) return undefined;
    const onEvent = (e) => {
      if (e.type === "keydown" ? e.key !== "Escape" || e.isComposing : e.target.closest?.(`${box}, ${button}`)) return;
      flushSync(() => close(false)); // the button may be hidden while the box is open
      if (e.type === "keydown") document.querySelector(button)?.focus();
    };
    const events = ["pointerdown", "focusin", "keydown"];
    events.forEach((type) => document.addEventListener(type, onEvent));
    return () => events.forEach((type) => document.removeEventListener(type, onEvent));
  }, [open, box, button, close]);
}
