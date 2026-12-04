import type { Aircraft } from "../lib/map-data";
import { deg, name, track, utc } from "../lib/display";
export default function AircraftCard({ aircraft, samples }: {
    aircraft: Aircraft;
    samples: number;
}) {
    return <div className="detail">
    <div className="detail-id"><strong>{name(aircraft.observation)}</strong><span className="data">{aircraft.observation.icao24}</span></div>
    <dl>
     <div className="wide"><dt>Position</dt><dd className="data">{deg(aircraft.observation.latitude)}°, {deg(aircraft.observation.longitude)}°</dd></div>
     <div><dt>Track</dt><dd className="data">{track(aircraft.observation.true_track)}</dd></div>
     <div><dt>Position time</dt><dd className="data">{utc(aircraft.observation.time_position)} UTC</dd></div>
     <div><dt>Last contact</dt><dd className="data">{utc(aircraft.observation.last_contact)} UTC</dd></div>
     <div><dt>Samples in window</dt><dd className="data">{samples}</dd></div>
     <div><dt>Freshness</dt><dd>{aircraft.freshness}</dd></div>
     <div className="wide"><dt>Source</dt><dd className="data">{aircraft.observation.source_name}</dd></div>
    </dl>
   </div>;
}
