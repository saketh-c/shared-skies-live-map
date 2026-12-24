/**
 * Closes a box that lies over the map when anything outside it is touched, or
 * with Escape, which also gives the keyboard focus back to its button.
 * box, button: selectors. close: a state setter, called with false.
 */
import { useEffect } from "react";

export function useDismiss(open, box, button, close) {
  useEffect(() => {
    if (!open) return undefined;
    const onEvent = (e) => {
      if (e.type === "keydown" ? e.key !== "Escape" : e.target.closest?.(`${box}, ${button}`)) return;
      close(false);
      if (e.type === "keydown") document.querySelector(button)?.focus();
    };
    document.addEventListener("pointerdown", onEvent);
    document.addEventListener("keydown", onEvent);
    return () => {
      document.removeEventListener("pointerdown", onEvent);
      document.removeEventListener("keydown", onEvent);
    };
  }, [open, box, button, close]);
}
