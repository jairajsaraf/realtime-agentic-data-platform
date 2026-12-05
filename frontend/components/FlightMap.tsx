"use client";
import { useEffect, useRef, useState } from "react";
import L from "leaflet";
import type { Aircraft, Observation } from "../lib/map-data";
import { utc } from "../lib/display";

const esc = (s: string) => s.replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]!));
const label = (o: Observation) => o.callsign?.trim() || o.icao24;
const PLANE = "M16 3 L21 14 L29 19 L29 22 L19 19 L19 26 L22 29 L16 27 L10 29 L13 26 L13 19 L3 22 L3 19 L11 14 Z";

// One template for every marker. Only a bounded number enters the SVG; the callsign is escaped text.
function glyphHtml(o: Observation, selected: boolean) {
    const heading = typeof o.true_track === "number" && Number.isFinite(o.true_track) ? ((o.true_track % 360) + 360) % 360 : null;
    let shape: string, tag: string;
    if (o.on_ground === true) { tag = "ground"; shape = `<path d="M16 8 L24 16 L16 24 L8 16 Z"/>`; }
    else if (heading === null) { tag = "unknown"; shape = `<circle cx="16" cy="16" r="7"/>`; }
    else { tag = String(heading); shape = `<path d="${PLANE}" transform="rotate(${heading} 16 16)"/>`; }
    const text = selected ? `<span class="tag">${esc(label(o))} <span class="data">${utc(o.last_contact)} UTC</span></span>` : "";
    return `<span class="ac"><svg width="32" height="32" viewBox="0 0 32 32" aria-hidden="true" data-heading="${tag}">${shape}</svg>${text}</span>`;
}

const query = (q: string) => typeof window !== "undefined" && window.matchMedia(q).matches;

export default function FlightMap({ aircraft, selected, exploring, onSelect, onFailure }: {
    aircraft: Aircraft[];
    selected: string | null;
    exploring: boolean;
    onSelect: (id: string) => void;
    onFailure: () => void;
}) {
    const root = useRef<HTMLDivElement>(null), map = useRef<L.Map | null>(null), layers = useRef<L.LayerGroup | null>(null), fitted = useRef(false);
    const [wide, setWide] = useState(false);
    useEffect(() => { const mq = window.matchMedia("(min-width:1100px)"); setWide(mq.matches); const on = (e: MediaQueryListEvent) => setWide(e.matches); mq.addEventListener("change", on); return () => mq.removeEventListener("change", on); }, []);
    useEffect(() => { if (!root.current)
        return; const m = L.map(root.current, { center: [31.5, -96.5], zoom: 6, zoomSnap: 0.25, zoomControl: false, scrollWheelZoom: false, dragging: false, doubleClickZoom: false, touchZoom: false, boxZoom: false, keyboard: false }); map.current = m; fitted.current = false; layers.current = L.layerGroup().addTo(m); const tiles = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 16, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' }).addTo(m); tiles.on("tileerror", onFailure);
        // A new map instance (e.g. the dev StrictMode remount) starts unfitted, so the first frame frames it.
        // Chart graticule every 2°, drawn below markers so the chart still reads when tiles fail. Covers lat ±80 / all longitudes, so it does not depend on the live airspace.
        const grid = { className: "graticule", interactive: false, weight: 1 };
        for (let lat = -80; lat <= 80; lat += 2) L.polyline([[lat, -180], [lat, 180]], grid).addTo(m);
        for (let lon = -180; lon <= 180; lon += 2) L.polyline([[-80, lon], [80, lon]], grid).addTo(m);
        const observer = new ResizeObserver(() => m.invalidateSize()); observer.observe(root.current); return () => { observer.disconnect(); m.remove(); map.current = null; }; }, [onFailure]);
    const interactive = wide || exploring;
    useEffect(() => { const m = map.current; if (!m)
        return; for (const handler of [m.dragging, m.doubleClickZoom, m.touchZoom, m.boxZoom])
        interactive ? handler.enable() : handler.disable(); exploring ? m.keyboard.enable() : m.keyboard.disable(); m.scrollWheelZoom.disable(); if (interactive) {
        const control = L.control.zoom({ position: "topright" }).addTo(m);
        return () => { control.remove(); };
    } }, [interactive, exploring]);
    useEffect(() => {
        const m = map.current, g = layers.current;
        if (!m || !g)
            return;
        g.clearLayers();
        for (const a of aircraft) {
            const o = a.observation;
            const isSelected = o.icao24 === selected;
            const icon = L.divIcon({
                className: `aircraft-marker${isSelected ? " selected" : ""}${a.freshness === "stale" ? " stale" : ""}`,
                html: glyphHtml(o, isSelected),
                iconSize: [32, 32],
                iconAnchor: [16, 16],
            });
            const marker = L.marker([o.latitude!, o.longitude!], {
                icon,
                interactive: true,
                keyboard: exploring,
                zIndexOffset: isSelected ? 1000 : 0,
                title: label(o),
            }).addTo(g);
            marker.on("click", () => onSelect(o.icao24));
            // Leaflet 1.9.4 fires no click on Enter, so activate on keypress.
            marker.on("keypress", (e: L.LeafletEvent) => { const k = (e as L.LeafletKeyboardEvent).originalEvent.key; if (k === "Enter" || k === " ") { (e as L.LeafletKeyboardEvent).originalEvent.preventDefault(); onSelect(o.icao24); } });
            if (isSelected)
                for (const segment of a.segments)
                    L.polyline(segment, { className: "trail", dashArray: "6 6", weight: 3, interactive: false }).addTo(g);
        }
        if (!fitted.current && aircraft.length) {
            // The selected trail is part of the first fit, so it starts inside the frame.
            m.fitBounds(L.latLngBounds(aircraft.flatMap(a => [[a.observation.latitude!, a.observation.longitude!] as [number, number], ...a.segments.flat()])), { padding: [40, 40], maxZoom: 7, animate: !query("(prefers-reduced-motion: reduce)") });
            fitted.current = true;
        }
    }, [aircraft, selected, exploring, onSelect]);
    // Keyed on the selection only: adding aircraft would snap the map back on every 15 s refresh.
    useEffect(() => {
        const o = aircraft.find(a => a.observation.icao24 === selected)?.observation;
        if (exploring && o)
            map.current?.panTo([o.latitude!, o.longitude!], { animate: false });
    }, [selected]);
    return <div ref={root} className="flight-map" aria-label="Aircraft observation map" role="region"/>;
}
