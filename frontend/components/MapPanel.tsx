"use client";
import dynamic from "next/dynamic";
import { useCallback, useEffect, useRef, useState } from "react";
import type { Aircraft, MapFrame } from "../lib/map-data";
import { name, utcIso } from "../lib/display";
const FlightMap = dynamic(() => import("./FlightMap"), { ssr: false, loading: () => <div className="map-loading">Loading map…</div> });
export default function MapPanel({ frame, aircraft, selected, exploring, onSelect, onToggleExplore, exploreButtonRef, mapTitleRef, mapRegionRef }: {
    frame: MapFrame | null;
    aircraft: Aircraft[];
    selected: string | null;
    exploring: boolean;
    onSelect: (icao24: string, from: "map" | "select") => void;
    onToggleExplore: () => void;
    exploreButtonRef: React.RefObject<HTMLButtonElement | null>;
    mapTitleRef: React.RefObject<HTMLHeadingElement | null>;
    mapRegionRef: React.RefObject<HTMLDivElement | null>;
}) {
    const [tileError, setTileError] = useState(false);
    const failTiles = useCallback(() => setTileError(true), []);
    const tap = useCallback((id: string) => onSelect(id, "map"), [onSelect]);
    const chart = useRef<HTMLElement>(null);
    // The card sits beside the chart, so it learns how much of the chart the strip, notice and legend cover from variables on .console.
    useEffect(() => {
        const el = chart.current, host = el?.closest<HTMLElement>(".console");
        if (!el || !host) return;
        const parts = () => [...el.querySelectorAll<HTMLElement>(exploring ? ".chart-strip, .notice, .map-legend, .leaflet-control-zoom" : ".chart-strip, .notice, .map-legend")];
        const measure = () => {
            const c = el.getBoundingClientRect();
            let top = 0, bottom = 0;
            for (const part of parts()) { const r = part.getBoundingClientRect(); if (r.top - c.top < c.height / 2) top = Math.max(top, r.bottom - c.top); else bottom = Math.max(bottom, c.bottom - r.top); }
            host.style.setProperty("--card-top", `${top + 12}px`);
            host.style.setProperty("--card-bottom", `${bottom + 12}px`);
        };
        const observer = new ResizeObserver(measure);
        observer.observe(el); parts().forEach(p => observer.observe(p)); measure();
        return () => { observer.disconnect(); host.style.removeProperty("--card-top"); host.style.removeProperty("--card-bottom"); };
    }, [exploring, tileError]);
    return <section className="chart" id="chart" aria-label="Chart" ref={chart}>
   <div className="map-region" ref={mapRegionRef}><FlightMap aircraft={aircraft} selected={selected} exploring={exploring} onSelect={tap} onFailure={failTiles}/></div>
   <div className="chart-strip">
    <button className="button" type="button" ref={exploreButtonRef} onClick={onToggleExplore}>{exploring ? "Back to console" : "Explore map"}</button>
    {frame && <span className="mode-pill">{frame.mode === "opensky" ? "OpenSky observations" : "Synthetic data"}</span>}
    {frame && <span className="data">{utcIso(frame.window.start)}–{utcIso(frame.window.end)} UTC</span>}
    {frame && <span className="strip-snap">Data version <span className="data">{frame.snapshot_id ?? "unavailable"}</span></span>}
    <span className="strip-hint">Tap an aircraft, or pick it from the list.</span>
   </div>
   <div className="map-heading" hidden={!exploring}><h2 ref={mapTitleRef} tabIndex={-1}>Explore Observations</h2><p>Drag to pan. Select a marker or choose an aircraft.</p>
    <label className="aircraft-select">Select aircraft<select value={selected ?? ""} onChange={e => e.target.value && onSelect(e.target.value, "select")}><option value="">Choose an aircraft</option>{aircraft.map(a => <option value={a.observation.icao24} key={a.observation.icao24}>{name(a.observation)}</option>)}</select></label></div>
   {tileError && <p className="notice">Map tiles are unavailable. The chart grid, aircraft and agent remain usable.</p>}
   <div className="map-legend" aria-hidden="true"><span className="legend-dot"/>{!frame ? "Aircraft position" : frame.mode === "opensky" ? "Observed position" : "Synthetic position"}{selected && <><span className="legend-line"/>Selected trail</>}</div>
  </section>;
}
