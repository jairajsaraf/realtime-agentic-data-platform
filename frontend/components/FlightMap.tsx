"use client";
import { useEffect, useRef } from "react";
import L from "leaflet";
import type { Aircraft } from "../lib/map-data";
export default function FlightMap({ aircraft, selected, exploring, onSelect, onFailure }: {
    aircraft: Aircraft[];
    selected: string | null;
    exploring: boolean;
    onSelect: (id: string) => void;
    onFailure: () => void;
}) {
    const root = useRef<HTMLDivElement>(null), map = useRef<L.Map | null>(null), layers = useRef<L.LayerGroup | null>(null), fitted = useRef(false);
    useEffect(() => { if (!root.current)
        return; const m = L.map(root.current, { center: [31.5, -96.5], zoom: 6, zoomSnap: 0.25, zoomControl: false, scrollWheelZoom: false, dragging: false, doubleClickZoom: false, touchZoom: false, boxZoom: false, keyboard: false }); map.current = m; fitted.current = false; layers.current = L.layerGroup().addTo(m); const tiles = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 16, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' }).addTo(m); tiles.on("tileerror", onFailure);
        // A new map instance (e.g. the dev StrictMode remount) starts unfitted, so the first frame frames it.
        // Chart graticule every 2°, drawn below markers so the chart still reads when tiles fail. Covers lat ±80 / all longitudes, so it does not depend on the live airspace.
        const grid = { className: "graticule", interactive: false, weight: 1 };
        for (let lat = -80; lat <= 80; lat += 2) L.polyline([[lat, -180], [lat, 180]], grid).addTo(m);
        for (let lon = -180; lon <= 180; lon += 2) L.polyline([[-80, lon], [80, lon]], grid).addTo(m);
        const observer = new ResizeObserver(() => m.invalidateSize()); observer.observe(root.current); return () => { observer.disconnect(); m.remove(); map.current = null; }; }, [onFailure]);
    useEffect(() => { const m = map.current; if (!m)
        return; for (const handler of [m.dragging, m.doubleClickZoom, m.touchZoom, m.boxZoom, m.keyboard])
        exploring ? handler.enable() : handler.disable(); m.scrollWheelZoom.disable(); if (exploring) {
        const control = L.control.zoom({ position: "topright" }).addTo(m);
        return () => { control.remove(); };
    } }, [exploring]);
    useEffect(() => {
        const m = map.current, g = layers.current;
        if (!m || !g)
            return;
        g.clearLayers();
        for (const a of aircraft) {
            const o = a.observation;
            const isSelected = o.icao24 === selected;
            const heading = typeof o.true_track === "number" && Number.isFinite(o.true_track)
                ? ((o.true_track % 360) + 360) % 360 : null;
            // Only a bounded numeric angle enters this fixed SVG template. Colours come from theme tokens in globals.css.
            const symbol = heading === null
                ? `<circle cx="16" cy="16" r="6" fill="currentColor" stroke-width="2"/>`
                : `<path d="M16 3 L21 14 L29 19 L29 22 L19 19 L19 26 L22 29 L16 27 L10 29 L13 26 L13 19 L3 22 L3 19 L11 14 Z" fill="currentColor" stroke-width="1.5" transform="rotate(${heading} 16 16)"/>`;
            const icon = L.divIcon({
                className: isSelected ? "aircraft-marker selected" : "aircraft-marker",
                html: `<svg width="32" height="32" viewBox="0 0 32 32" aria-hidden="true" data-heading="${heading ?? "unknown"}">${symbol}</svg>`,
                iconSize: [32, 32],
                iconAnchor: [16, 16],
            });
            const marker = L.marker([o.latitude!, o.longitude!], {
                icon,
                opacity: a.freshness === "stale" ? .4 : 1,
                interactive: exploring,
                keyboard: exploring,
                title: o.callsign?.trim() || o.icao24,
            }).addTo(g);
            const label = document.createElement("span");
            label.textContent = o.callsign?.trim() || o.icao24;
            marker.bindTooltip(label, { direction: "right", permanent: isSelected });
            marker.on("click", () => onSelect(o.icao24));
            if (isSelected)
                for (const segment of a.segments)
                    L.polyline(segment, { color: "#ad6919", weight: 3, interactive: false }).addTo(g);
        }
        if (!fitted.current && aircraft.length) {
            // The selected trail is part of the first fit, so it starts inside the frame.
            m.fitBounds(L.latLngBounds(aircraft.flatMap(a => [[a.observation.latitude!, a.observation.longitude!] as [number, number], ...a.segments.flat()])), { padding: [40, 40], maxZoom: 7 });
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
