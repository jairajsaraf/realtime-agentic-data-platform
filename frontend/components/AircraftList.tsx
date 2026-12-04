import type { Aircraft } from "../lib/map-data";
import { name, track } from "../lib/display";
export default function AircraftList({ aircraft, current, onSelect }: {
    aircraft: Aircraft[];
    current: string | null;
    onSelect: (id: string) => void;
}) {
    if (aircraft.length === 0) return null;
    return <ul className="fleet-list">{aircraft.map(a => { const o = a.observation, on = o.icao24 === current; return <li key={o.icao24}><button type="button" aria-label={`${name(o)}, ${track(o.true_track)}`} aria-pressed={on} className={on ? "on" : ""} data-icao24={o.icao24} onClick={() => onSelect(o.icao24)}><span className="fl-name">{name(o)}</span><span className="data">{track(o.true_track)}</span></button></li>; })}</ul>;
}
