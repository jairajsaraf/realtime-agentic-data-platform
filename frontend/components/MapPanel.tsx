"use client";
import dynamic from "next/dynamic";
import type { Aircraft, MapFrame } from "../lib/map-data";
import { utcIso } from "../lib/display";
const FlightMap = dynamic(() => import("./FlightMap"), { ssr: false, loading: () => <div className="map-loading">Loading map…</div> });
export default function MapPanel({ aircraft, current, frame, exploring, tileError, onSelect, onFailure, regionRef, titleRef }: {
    aircraft: Aircraft[];
    current: string | null;
    frame: MapFrame | null;
    exploring: boolean;
    tileError: boolean;
    onSelect: (id: string) => void;
    onFailure: () => void;
    regionRef: React.RefObject<HTMLDivElement | null>;
    titleRef: React.RefObject<HTMLHeadingElement | null>;
}) {
    return <section className="chart" id="chart" aria-label="Chart">
   <div className="map-region" ref={regionRef}><FlightMap aircraft={aircraft} selected={current} exploring={exploring} onSelect={onSelect} onFailure={onFailure}/></div>
   <div className="chart-strip">
    <span className="strip-mode">{frame?.mode === "opensky" ? "OpenSky observations" : "Synthetic observations"}</span>
    {frame && <span className="data">{utcIso(frame.window.start)}–{utcIso(frame.window.end)} UTC</span>}
    {frame && <span className="strip-snap">Snapshot <span className="data">{frame.snapshot_id ?? "unavailable"}</span></span>}
   </div>
   <div className="map-heading" hidden={!exploring}><h2 ref={titleRef} tabIndex={-1}>Explore observations</h2><p>Drag to pan. Select a marker or choose an aircraft.</p></div>
   {tileError && <p className="notice">Map tiles are unavailable. The chart grid, aircraft and agent remain usable.</p>}
   <div className="map-legend" aria-hidden="true"><span className="legend-dot"/>{frame?.mode === "opensky" ? "Observed position" : "Synthetic position"}<span className="legend-line"/>Selected trail</div>
  </section>;
}
