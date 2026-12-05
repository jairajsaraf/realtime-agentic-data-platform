"use client";
import { useEffect, useRef, useState } from "react";
import L from "leaflet";
import type { Aircraft, Observation } from "../lib/map-data";
import { utc } from "../lib/display";
import { useThemeMode } from "../lib/theme";

const esc = (s: string) => s.replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]!));
const label = (o: Observation) => o.callsign?.trim() || o.icao24;
const PLANE = "M16 3 L21 14 L29 19 L29 22 L19 19 L19 26 L22 29 L16 27 L10 29 L13 26 L13 19 L3 22 L3 19 L11 14 Z";

// One template for every marker. Only a bounded number enters the SVG; the callsign is escaped text.
function glyphHtml(o: Observation, selected: boolean, enter: boolean) {
    const heading = typeof o.true_track === "number" && Number.isFinite(o.true_track) ? ((o.true_track % 360) + 360) % 360 : null;
    let shape: string, tag: string;
    if (o.on_ground === true) { tag = "ground"; shape = `<path d="M16 8 L24 16 L16 24 L8 16 Z"/>`; }
    else if (heading === null) { tag = "unknown"; shape = `<circle cx="16" cy="16" r="7"/>`; }
    else { tag = String(heading); shape = `<path d="${PLANE}" transform="rotate(${heading} 16 16)"/>`; }
    const text = selected ? `<span class="tag">${esc(label(o))} <span class="data">${utc(o.last_contact)} UTC</span></span>` : "";
    return `<span class="ac${enter ? " enter" : ""}"><svg width="32" height="32" viewBox="0 0 32 32" aria-hidden="true" data-heading="${tag}">${shape}</svg>${text}</span>`;
}

const OSM = { url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png", attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' };
// No key in code: the owner registers the domain with Stadia. Until then the first failed Stadia tile switches to OSM for the rest of the page session.
const STADIA = { url: "https://tiles.stadiamaps.com/tiles/alidade_smooth_dark/{z}/{x}/{y}{r}.png", attribution: '&copy; <a href="https://stadiamaps.com/attribution/" target="_blank">Stadia Maps</a> &copy; <a href="https://openmaptiles.org/" target="_blank">OpenMapTiles</a> &copy; <a href="https://www.openstreetmap.org/copyright" target="_blank">OpenStreetMap</a>' };
let stadiaFailed = false;

export default function FlightMap({ aircraft, selected, exploring, onSelect, onFailure }: {
    aircraft: Aircraft[];
    selected: string | null;
    exploring: boolean;
    onSelect: (id: string) => void;
    onFailure: () => void;
}) {
    const root = useRef<HTMLDivElement>(null), map = useRef<L.Map | null>(null), layers = useRef<L.LayerGroup | null>(null), trails = useRef<L.LayerGroup | null>(null), markers = useRef(new Map<string, { marker: L.Marker; key: string }>()), pick = useRef(onSelect), fitted = useRef(false);
    const [wide, setWide] = useState(false), [fb, setFallback] = useState(0), mode = useThemeMode();
    useEffect(() => { const mq = window.matchMedia("(min-width:1100px)"); setWide(mq.matches); const on = (e: MediaQueryListEvent) => setWide(e.matches); mq.addEventListener("change", on); return () => mq.removeEventListener("change", on); }, []);
    useEffect(() => { if (!root.current)
        return; const m = L.map(root.current, { center: [31.5, -96.5], zoom: 6, zoomSnap: 0.25, zoomControl: false, scrollWheelZoom: false, dragging: false, doubleClickZoom: false, touchZoom: false, boxZoom: false, keyboard: false }); map.current = m; fitted.current = false; markers.current.clear(); layers.current = L.layerGroup().addTo(m); trails.current = L.layerGroup().addTo(m);
        // A new map instance (e.g. the dev StrictMode remount) starts unfitted, so the first frame frames it.
        // Chart graticule every 2°, drawn below markers so the chart still reads when tiles fail. Covers lat ±80 / all longitudes, so it does not depend on the live airspace.
        const grid = { className: "graticule", interactive: false, weight: 1 };
        for (let lat = -80; lat <= 80; lat += 2) L.polyline([[lat, -180], [lat, 180]], grid).addTo(m);
        for (let lon = -180; lon <= 180; lon += 2) L.polyline([[-80, lon], [80, lon]], grid).addTo(m);
        const observer = new ResizeObserver(() => m.invalidateSize()); observer.observe(root.current); return () => { observer.disconnect(); m.remove(); map.current = null; }; }, [onFailure]);
    // One tile layer at a time, so one attribution. Light is OSM; dark is Stadia until a Stadia tile fails, then OSM with the CSS filter.
    useEffect(() => {
        const m = map.current;
        if (!m)
            return;
        const stadia = mode === "dark" && !stadiaFailed, source = stadia ? STADIA : OSM, el = m.getContainer();
        el.classList.toggle("tiles-fallback", mode === "dark" && stadiaFailed);
        const layer = L.tileLayer(source.url, { maxZoom: 16, attribution: source.attribution }).addTo(m);
        layer.on("tileerror", () => { if (!stadia) return onFailure(); if (stadiaFailed) return; stadiaFailed = true; setFallback(n => n + 1); });
        return () => { layer.remove(); el.classList.remove("tiles-fallback"); };
    }, [mode, onFailure, fb]);
    pick.current = onSelect;
    const interactive = wide || exploring;
    useEffect(() => { const m = map.current; if (!m)
        return; for (const handler of [m.dragging, m.doubleClickZoom, m.touchZoom, m.boxZoom])
        interactive ? handler.enable() : handler.disable(); exploring ? m.keyboard.enable() : m.keyboard.disable(); m.scrollWheelZoom.disable(); if (interactive) {
        const control = L.control.zoom({ position: "topright" }).addTo(m);
        return () => { control.remove(); };
    } }, [interactive, exploring]);
    // Markers are updated in place, keyed by icao24, so a keyboard-focused marker keeps its DOM node across refreshes.
    useEffect(() => {
        const m = map.current, g = layers.current, t = trails.current;
        if (!m || !g || !t)
            return;
        const seen = new Set<string>();
        t.clearLayers();
        for (const a of aircraft) {
            const o = a.observation, id = o.icao24, isSelected = id === selected;
            seen.add(id);
            const cls = `aircraft-marker${isSelected ? " selected" : ""}${a.freshness === "stale" ? " stale" : ""}`;
            const existing = markers.current.get(id);
            const html = glyphHtml(o, isSelected, !existing);
            const key = cls + html;
            const icon = () => L.divIcon({ className: cls, html, iconSize: [32, 32], iconAnchor: [16, 16] });
            let entry = existing;
            if (!entry) {
                const marker = L.marker([o.latitude!, o.longitude!], { icon: icon(), interactive: true, keyboard: false, zIndexOffset: isSelected ? 1000 : 0, title: label(o) }).addTo(g);
                marker.on("click", () => pick.current(id));
                // Leaflet 1.9.4 fires no click on Enter, so activate on keypress.
                marker.on("keypress", (e: L.LeafletEvent) => { const k = (e as L.LeafletKeyboardEvent).originalEvent.key; if (k === "Enter" || k === " ") { (e as L.LeafletKeyboardEvent).originalEvent.preventDefault(); pick.current(id); } });
                entry = { marker, key };
                markers.current.set(id, entry);
            } else {
                entry.marker.setLatLng([o.latitude!, o.longitude!]);
                entry.marker.setZIndexOffset(isSelected ? 1000 : 0);
                if (entry.key !== key) { entry.marker.setIcon(icon()); entry.key = key; }
            }
            const el = entry.marker.getElement();
            if (el) {
                el.title = label(o);
                if (exploring) { el.tabIndex = 0; el.setAttribute("role", "button"); } else { el.removeAttribute("tabindex"); el.removeAttribute("role"); }
            }
            if (isSelected)
                for (const segment of a.segments)
                    L.polyline(segment, { className: "trail", dashArray: "6 6", weight: 3, interactive: false }).addTo(t);
        }
        for (const [id, { marker }] of markers.current)
            if (!seen.has(id)) { g.removeLayer(marker); markers.current.delete(id); }
        if (!fitted.current && aircraft.length) {
            // The selected trail is part of the first fit, so it starts inside the frame.
            m.fitBounds(L.latLngBounds(aircraft.flatMap(a => [[a.observation.latitude!, a.observation.longitude!] as [number, number], ...a.segments.flat()])), { padding: [40, 40], maxZoom: 7, animate: false });
            fitted.current = true;
        }
    }, [aircraft, selected, exploring]);
    // Keyed on the selection only: adding aircraft would snap the map back on every 15 s refresh.
    useEffect(() => {
        const o = aircraft.find(a => a.observation.icao24 === selected)?.observation;
        if (exploring && o)
            map.current?.panTo([o.latitude!, o.longitude!], { animate: false });
    }, [selected]);
    // At desktop widths the card sits over one side of the chart: bring the selected trail (or, if it is too wide to clear the card, the marker) out from under it. Leaflet's panInside pans the minimum amount, and only on selection, on toggling Explore and on crossing the breakpoint.
    useEffect(() => {
        const sel = aircraft.find(a => a.observation.icao24 === selected), o = sel?.observation;
        const m = map.current, card = document.querySelector(".card");
        if (!o || !m || !card || !wide) return;
        m.invalidateSize({ animate: false });
        const c = m.getContainer().getBoundingClientRect(), k = card.getBoundingClientRect(), gap = 32;
        const motion = !window.matchMedia("(prefers-reduced-motion:reduce)").matches;
        const left = k.left + k.width / 2 < c.left + c.width / 2;
        const pts: [number, number][] = [[o.latitude!, o.longitude!], ...sel!.segments.flat() as [number, number][]];
        const xs = pts.map(p => m.latLngToContainerPoint(p).x), edge = (left ? Math.min : Math.max)(...xs);
        const room = left ? c.right - k.right - gap : k.left - c.left - gap;
        const target = Math.max(...xs) - Math.min(...xs) < room ? pts[xs.indexOf(edge)] : pts[0];
        m.panInside(target, left ? { paddingTopLeft: [k.right - c.left + gap, 0], animate: motion } : { paddingBottomRight: [c.right - k.left + gap, 0], animate: motion });
    }, [selected, exploring, wide]);
    return <div ref={root} className="flight-map" aria-label="Aircraft observation map" role="region"/>;
}
