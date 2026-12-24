import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App.jsx";
import "./fonts.css";
import "./App.css";

/**
 * Safari runs this script as soon as it arrives, even with the stylesheet still
 * on its way, and the map would then measure a page that has no layout yet. So
 * wait until App.css counts (it sets --bg-base), for a few seconds at most.
 */
const STYLE_WAIT_MS = 5000;
const styled = () => getComputedStyle(document.documentElement).getPropertyValue("--bg-base") !== "";

(function start() {
  if (!styled() && performance.now() < STYLE_WAIT_MS) {
    setTimeout(start, 16);
    return;
  }
  ReactDOM.createRoot(document.getElementById("root")).render(<App />);
})();
