"use client";
import { useEffect, useRef, type ReactNode } from "react";
import type { Aircraft, MapFrame } from "../lib/map-data";
import { deg, track, utc } from "../lib/display";
import { callsignGroup } from "../lib/callsign";
import { NOT_REPORTED, categoryLabel, duration, feet, knots, positionSourceLabel, verticalRate } from "../lib/format";

const text = (v: string | null | undefined) => v && v.trim() ? v.trim() : NOT_REPORTED;
const FRESHNESS = { historical: "Historical sample", stale: "Stale (over a minute old)", recent: "Recent", unknown: "Unknown" };

export default function AircraftCard({ aircraft, frame, focusHeading, onClose }: {
    aircraft: Aircraft;
    frame: MapFrame;
    focusHeading: boolean;
    onClose: () => void;
}) {
    const heading = useRef<HTMLHeadingElement>(null), o = aircraft.observation;
    useEffect(() => { if (focusHeading) heading.current?.focus(); }, [focusHeading, o.icao24]);
    const samples = frame.observations.filter(x => x.icao24 === o.icao24).length;
    const group = callsignGroup(o.callsign);
    const airline = group.kind === "prefix" ? group.label : group.kind === "other" ? "Not inferred: the callsign does not follow the airline pattern" : "Not inferred: no callsign";
    const delay = Math.round((Date.parse(o.ingest_time) - Date.parse(o.event_time)) / 1000);
    const age = o.time_position === null || aircraft.freshness === "historical" ? null : Math.max(0, Math.round(Date.now() / 1000 - o.time_position));
    const position = deg(o.latitude) === "—" || deg(o.longitude) === "—" ? NOT_REPORTED : `${deg(o.latitude)}°, ${deg(o.longitude)}°`;
    const baro = feet(o.baro_altitude), geo = feet(o.geo_altitude);
    const alt = (label: string, value: string, metres: number | null | undefined): ReactNode => <span key={label} title={value === NOT_REPORTED ? undefined : `${(Math.round(metres!) || 0).toLocaleString("en-US")} m`}>{label} {value}</span>;
    const altitude = baro === NOT_REPORTED && geo === NOT_REPORTED ? [] : [alt("Barometric", baro, o.baro_altitude), alt("Geometric", geo, o.geo_altitude)];
    const vr = verticalRate(o.vertical_rate);
    const rows: [string, ReactNode, string?][] = [
        ["ICAO24 address", o.icao24],
        ["Airline (inferred from callsign prefix)", airline],
        ["Position", position],
        ["Track", o.true_track === null ? NOT_REPORTED : track(o.true_track)],
        ["Position time", o.time_position === null ? NOT_REPORTED : `${utc(o.time_position)} UTC${age === null ? "" : ` (${age < 90 ? `${age} s` : `${Math.round(age / 60)} min`} ago)`}`],
        ["Freshness", FRESHNESS[aircraft.freshness]],
        ["Ingest delay", Number.isFinite(delay) ? <span className="data" title={`${delay.toLocaleString("en-US")} s`}>{duration(delay)}</span> : NOT_REPORTED, "Time before our system stored it"],
        ["Samples and trail segments", `${samples} ${samples === 1 ? "sample" : "samples"}, ${aircraft.segments.length} ${aircraft.segments.length === 1 ? "trail segment" : "trail segments"}`],
        ["Origin country (inferred)", text(o.origin_country), "Inferred from the ICAO 24-bit address, not a registration record"],
        ["Altitude", altitude.length ? <>{altitude.map((a, i) => <span key={i} className="line">{a}</span>)}</> : NOT_REPORTED],
        ["Airborne or on ground", typeof o.on_ground === "boolean" ? (o.on_ground ? "On ground" : "Airborne") : NOT_REPORTED],
        ["Ground speed", knots(o.velocity)],
        ["Vertical rate", vr.trend ? `${vr.text} (${vr.trend})` : vr.text],
        ["Squawk", text(o.squawk), "Transponder code"],
        ...(o.spi === true ? [["Special purpose indicator", "Active", "Pilot-activated identification signal"] as [string, ReactNode, string]] : []),
        ["Position source", positionSourceLabel(o.position_source), "How the position was measured"],
        ["Emitter category", categoryLabel(o.category), "Type of aircraft, as broadcast"],
    ];
    return <section className="card" aria-labelledby="card-title">
    <div className="card-head"><h2 id="card-title" tabIndex={-1} ref={heading}>{o.callsign?.trim() || o.icao24}</h2><span className="data">Last contact {utc(o.last_contact)} UTC</span><button type="button" className="button" onClick={onClose}>Close</button></div>
    <dl className="region-scroll">
     {rows.map(([label, value, note]) => <div key={label}><dt>{label}</dt><dd className={typeof value === "string" ? "data" : undefined}>{value}</dd>{note && <dd className="caption">{note}</dd>}</div>)}
    </dl>
    <p className="card-foot">Source {/synthetic/i.test(o.source_name) ? "Synthetic data" : /^opensky/i.test(o.source_name) ? "OpenSky" : o.source_name}. Data version <span className="data">{frame.snapshot_id ?? "unavailable"}</span>.</p>
   </section>;
}
