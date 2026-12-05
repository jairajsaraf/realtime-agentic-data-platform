"use client";
import { useEffect, useRef } from "react";
import type { Aircraft, MapFrame } from "../lib/map-data";
import { deg, name, track, utc } from "../lib/display";
export default function AircraftCard({ aircraft, frame, focusHeading, onClose }: {
    aircraft: Aircraft;
    frame: MapFrame;
    focusHeading: boolean;
    onClose: () => void;
}) {
    const heading = useRef<HTMLHeadingElement>(null), o = aircraft.observation;
    useEffect(() => { if (focusHeading) heading.current?.focus(); }, [focusHeading, o.icao24]);
    const samples = frame.observations.filter(x => x.icao24 === o.icao24).length;
    return <section className="card" aria-labelledby="card-title">
    <div className="detail-id"><h2 id="card-title" tabIndex={-1} ref={heading}>{name(o)}</h2><span className="data">{o.icao24}</span><button type="button" className="button" onClick={onClose}>Close</button></div>
    <dl className="region-scroll">
     <div className="wide"><dt>Position</dt><dd className="data">{deg(o.latitude)}°, {deg(o.longitude)}°</dd></div>
     <div><dt>Track</dt><dd className="data">{track(o.true_track)}</dd></div>
     <div><dt>Position time</dt><dd className="data">{utc(o.time_position)} UTC</dd></div>
     <div><dt>Last contact</dt><dd className="data">{utc(o.last_contact)} UTC</dd></div>
     <div><dt>Samples in window</dt><dd className="data">{samples}</dd></div>
     <div><dt>Freshness</dt><dd>{aircraft.freshness}</dd></div>
     <div className="wide"><dt>Source</dt><dd className="data">{o.source_name}</dd></div>
    </dl>
   </section>;
}
