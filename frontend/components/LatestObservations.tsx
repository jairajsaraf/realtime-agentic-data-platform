"use client";
import { useMemo } from "react";
import type { MapFrame } from "../lib/map-data";
import { deg, name, track, utc } from "../lib/display";
export default function LatestObservations({ frame, current }: {
    frame: MapFrame | null;
    current: string | null;
}) {
    const feed = useMemo(() => frame ? [...frame.observations].sort((a, b) => b.last_contact - a.last_contact || a.icao24.localeCompare(b.icao24)).slice(0, 12) : [], [frame]);
    return <section className="feed" id="feed" aria-labelledby="feed-title">
   <div className="panel-head"><h2 id="feed-title">Latest Observations</h2>{frame && <span className="count data">{feed.length} of {frame.observations.length}</span>}</div>
   {feed.length ? <div className="feed-wrap"><table className="feed-table"><thead><tr><th scope="col">Time (UTC)</th><th scope="col">Aircraft</th><th scope="col">Position</th><th scope="col">Heading</th></tr></thead><tbody>{feed.map((o, i) => <tr key={`${o.icao24}-${o.last_contact}-${i}`} className={o.icao24 === current ? "on" : ""}><td className="data">{utc(o.last_contact)}</td><th scope="row" className="fl-name">{name(o)}</th><td className="data">{deg(o.latitude, 2)}, {deg(o.longitude, 2)}</td><td className="data">{track(o.true_track)}</td></tr>)}</tbody></table></div>
    : <p className="empty">{frame ? "No observations in this window." : "Waiting for observation data…"}</p>}
  </section>;
}
