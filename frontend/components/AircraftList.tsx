import type { Aircraft } from "../lib/map-data";
import { name, track } from "../lib/display";
export default function AircraftList({ aircraft, selected, onSelect, emptyMessage, children }: {
    aircraft: Aircraft[];
    selected: string | null;
    onSelect: (icao24: string) => void;
    emptyMessage: string;
    children?: React.ReactNode;
}) {
    return <section className="fleet" id="aircraft-list" tabIndex={-1} aria-labelledby="aircraft-title">
   <div className="panel-head"><h2 id="aircraft-title">Aircraft</h2><span className="count data">{aircraft.length}</span></div>
   <p className="fine-print">Select an aircraft to inspect it on the map.</p>
   {aircraft.length === 0 ? <p className="empty">{emptyMessage}</p> : <ul className="fleet-list region-scroll">{aircraft.map(a => { const o = a.observation, on = o.icao24 === selected; return <li key={o.icao24}><button type="button" aria-label={`${name(o)}, ${track(o.true_track)}`} aria-pressed={on} className={on ? "on" : ""} data-icao24={o.icao24} onClick={() => onSelect(o.icao24)}><span className="fl-name">{name(o)}</span><span className="data">{track(o.true_track)}</span></button></li>; })}</ul>}
   {children}
  </section>;
}
