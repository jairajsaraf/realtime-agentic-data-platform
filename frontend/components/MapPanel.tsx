"use client";
import dynamic from "next/dynamic";
import { useCallback, useState } from "react";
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
    return <section className="chart" id="chart" aria-label="Chart">
   <div className="map-region" ref={mapRegionRef}><FlightMap aircraft={aircraft} selected={selected} exploring={exploring} onSelect={tap} onFailure={failTiles}/></div>
   <div className="chart-strip">
    <button className="button" type="button" ref={exploreButtonRef} onClick={onToggleExplore}>{exploring ? "Back to console" : "Explore map"}</button>
    <span className="mode-pill">{frame?.mode === "opensky" ? "OpenSky observations" : "Synthetic data"}</span>
    {frame && <span className="data">{utcIso(frame.window.start)}–{utcIso(frame.window.end)} UTC</span>}
    {frame && <span className="strip-snap">Snapshot <span className="data">{frame.snapshot_id ?? "unavailable"}</span></span>}
    <span className="strip-hint">Tap an aircraft, or pick it from the list.</span>
   </div>
   <div className="map-heading" hidden={!exploring}><h2 ref={mapTitleRef} tabIndex={-1}>Explore Observations</h2><p>Drag to pan. Select a marker or choose an aircraft.</p>
    <label className="aircraft-select">Select aircraft<select value={selected ?? ""} onChange={e => e.target.value && onSelect(e.target.value, "select")}><option value="">Choose an aircraft</option>{aircraft.map(a => <option value={a.observation.icao24} key={a.observation.icao24}>{name(a.observation)}</option>)}</select></label></div>
   {tileError && <p className="notice">Map tiles are unavailable. The chart grid, aircraft and agent remain usable.</p>}
   <div className="map-legend" aria-hidden="true"><span className="legend-dot"/>{frame?.mode === "opensky" ? "Observed position" : "Synthetic position"}<span className="legend-line"/>Selected trail</div>
  </section>;
}
