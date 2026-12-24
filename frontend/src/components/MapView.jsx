/**
 * The map: the new WebGL one (map/MapGL.jsx) wherever it can run well, and the
 * classic Leaflet one (map/MapClassic.jsx) everywhere else, including when the
 * new one fails. Add ?map=classic or ?map=gl to the address to choose.
 */
import { memo, Suspense, useCallback, useContext, useState } from "react";
import { LanguageContext } from "../App";
import MapGL from "./map/MapGL.jsx";
import { engineSupported } from "./map/engine.js";
import { lazyPart, LoadGuard } from "./LoadGuard.jsx";
import "./MapView.css";

const MapClassic = lazyPart(() => import("./map/MapClassic.jsx"));

function chooseEngine() {
  let wanted = null;
  try { wanted = new URLSearchParams(window.location.search).get("map"); } catch (_) {}
  if (wanted !== "gl") return "classic"; // until the new map has been checked on the live site
  return engineSupported({ allowSoftware: true }) ? "gl" : "classic";
}

export default memo(function MapView(props) {
  const { lang } = useContext(LanguageContext);
  const [engine, setEngine] = useState(chooseEngine);
  const useClassic = useCallback(() => setEngine("classic"), []);
  const empty = <div className="map-root" />;
  if (engine === "gl") {
    return (
      <LoadGuard key="gl" fallback={empty} onFail={useClassic}>
        <MapGL {...props} onFail={useClassic} />
      </LoadGuard>
    );
  }
  return (
    <LoadGuard key="classic" lang={lang}>
      <Suspense fallback={empty}>
        <MapClassic {...props} />
      </Suspense>
    </LoadGuard>
  );
});
