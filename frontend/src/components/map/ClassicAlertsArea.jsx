/**
 * The Alerts tab on the classic map: flies to the area alerts cover, draws its
 * border, grays out everything else and outlines the ZIP code being looked at.
 * Leaving the tab flies back, unless the visitor has moved the map meanwhile.
 */
import { useEffect, useRef, useState } from "react";
import { useMap } from "react-leaflet";
import L from "leaflet";
import { whenAlertsArea } from "./alertsArea.js";
import { paddingIn } from "./camera.js";
import { zipAtPlace } from "./mapData.js";

export const AREA_PANE = "alertsAreaPane";
const WORLD = [[-85, -180], [-85, 180], [85, 180], [85, -180]];
const GRAY = { stroke: false, fillColor: "#24282f", fillOpacity: 0.86, interactive: false };
const line = (weight, color, opacity = 1) => ({ weight, color, opacity, lineJoin: "round", interactive: false });
const latLngs = (ring) => ring.map(([lon, lat]) => [lat, lon]);
const ringsOf = (geometry) => (geometry.type === "Polygon" ? geometry.coordinates : geometry.coordinates.flat());
const flight = (duration) => ({
  duration, easeLinearity: 0.2, animate: !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches,
});

/**
 * open: the Alerts tab is showing. zip: the ZIP code looked up in it. target:
 * the searched place, which the map flies to by itself. leaveView: something
 * else moves the map when the tab closes.
 */
export default function ClassicAlertsArea({ open, zip, target, onOutside, leaveView }) {
  const map = useMap();
  const [area, setArea] = useState(null);
  const moved = useRef(false); // since the tab opened, by the visitor
  const leaveViewRef = useRef(leaveView);
  leaveViewRef.current = leaveView;

  useEffect(() => (open && !area ? whenAlertsArea(setArea) : undefined), [open, area]);
  useEffect(() => {
    moved.current = true;
    if (open && area && target && !zipAtPlace(area, target.lon, target.lat)) onOutside?.();
  }, [target]);

  useEffect(() => {
    if (!open || !area) return undefined;
    const renderer = L.svg({ pane: AREA_PANE, padding: 0.5 });
    const group = L.layerGroup();
    const borders = [...area.outline, ...area.holes].map(latLngs);
    L.polygon([WORLD, ...area.outline.map(latLngs)], { ...GRAY, renderer }).addTo(group);
    area.holes.forEach((ring) => L.polygon(latLngs(ring), { ...GRAY, renderer }).addTo(group));
    L.polyline(borders, { ...line(8, "#38bdf8", 0.35), renderer }).addTo(group);
    L.polyline(borders, { ...line(2.5, "#ffffff"), renderer }).addTo(group);
    group.addTo(map);

    const el = map.getContainer();
    const back = { center: map.getCenter(), zoom: map.getZoom() };
    moved.current = false;
    const onMoved = (e) => {
      if (e.type !== "click" || e.target.closest?.(".leaflet-control-zoom")) moved.current = true;
    };
    const signs = ["wheel", "dblclick", "touchmove", "click"];
    map.on("dragstart", onMoved);
    signs.forEach((type) => el.addEventListener(type, onMoved, { passive: true, capture: true }));

    const [west, south, east, north] = area.bounds;
    const room = paddingIn(el, area.bounds);
    map.flyToBounds([[south, west], [north, east]], {
      ...flight(1.4), paddingTopLeft: [room.left, room.top], paddingBottomRight: [room.right, room.bottom],
    });

    return () => {
      map.off("dragstart", onMoved);
      signs.forEach((type) => el.removeEventListener(type, onMoved, { capture: true }));
      group.remove();
      map.removeLayer(renderer);
      if (!moved.current && !leaveViewRef.current) map.flyTo(back.center, back.zoom, flight(1.2));
    };
  }, [map, area, open]);

  useEffect(() => {
    const picked = open && zip ? area?.zips.find((z) => z.zip === zip) : null;
    if (!picked) return undefined;
    const renderer = L.svg({ pane: AREA_PANE, padding: 0.5 });
    const outline = L.polyline(ringsOf(picked.geometry).map(latLngs), { ...line(3, "#ffffff"), renderer }).addTo(map);
    return () => { outline.remove(); map.removeLayer(renderer); };
  }, [map, area, open, zip]);
  return null;
}
