export interface Observation {
  icao24: string;
  callsign: string | null;
  latitude: number | null;
  longitude: number | null;
  true_track: number | null;
  time_position: number | null;
  last_contact: number;
  event_time: string;
  ingest_time: string;
  source_name: string;
  // Added by newer backends; older ones omit them.
  origin_country?: string | null;
  baro_altitude?: number | null;
  geo_altitude?: number | null;
  on_ground?: boolean | null;
  velocity?: number | null;
  vertical_rate?: number | null;
  squawk?: string | null;
  spi?: boolean | null;
  position_source?: number | null;
  category?: number | null;
}

export interface MapFrame {
  snapshot_id: string | null;
  mode: "synthetic" | "opensky";
  window: { start: string; end: string };
  partial: boolean;
  observations: Observation[];
}

type Position = [number, number];

export interface Aircraft {
  observation: Observation;
  segments: Position[][];
  freshness: "historical" | "stale" | "recent" | "unknown";
}

export function validPosition(o: Observation) {
  return Number.isFinite(o.latitude) && Number.isFinite(o.longitude)
    && o.latitude! >= -90 && o.latitude! <= 90
    && o.longitude! >= -180 && o.longitude! <= 180;
}

function order(a: Observation, b: Observation) {
  return a.last_contact - b.last_contact
    || Date.parse(a.event_time) - Date.parse(b.event_time)
    || Date.parse(a.ingest_time) - Date.parse(b.ingest_time);
}

export function trail(rows: Observation[]): Position[][] {
  const sorted = [...rows].sort((a, b) =>
    (a.time_position ?? a.last_contact) - (b.time_position ?? b.last_contact));
  const groups = new Map<number, Observation[]>();
  for (const row of sorted) {
    const time = row.time_position ?? row.last_contact;
    const group = groups.get(time) ?? [];
    group.push(row);
    groups.set(time, group);
  }

  const segments: Position[][] = [];
  let segment: Position[] = [];
  let previous: Observation | undefined;
  const end = () => {
    if (segment.length > 1) segments.push(segment);
    segment = [];
    previous = undefined;
  };

  for (const group of groups.values()) {
    const row = group[0];
    const invalidOrConflicting = group.some(item =>
      !validPosition(item) || item.latitude !== row.latitude || item.longitude !== row.longitude);
    if (invalidOrConflicting || row.time_position === null) {
      end();
      continue;
    }
    if (previous && (row.time_position - previous.time_position! > 120
      || Math.abs(row.longitude! - previous.longitude!) > 180)) {
      end();
    }
    segment.push([row.latitude!, row.longitude!]);
    previous = row;
  }
  end();
  return segments;
}

export function deriveAircraft(frame: MapFrame, now = Date.now(), selected: string | null = null) {
  const groups = new Map<string, Observation[]>();
  for (const observation of frame.observations) {
    const group = groups.get(observation.icao24) ?? [];
    group.push(observation);
    groups.set(observation.icao24, group);
  }

  const aircraft: Aircraft[] = [];
  for (const rows of groups.values()) {
    rows.sort(order);
    const observation = rows.at(-1)!;
    const tied = rows.filter(row => order(observation, row) === 0);
    if (!validPosition(observation) || tied.some(row =>
      row.latitude !== observation.latitude || row.longitude !== observation.longitude)) {
      continue;
    }
    const age = observation.time_position === null ? null : now / 1000 - observation.time_position;
    let freshness: Aircraft["freshness"];
    if (frame.mode === "synthetic" || frame.partial) freshness = "historical";
    else if (age === null || age < 0) freshness = "unknown";
    else freshness = age > 60 ? "stale" : "recent";
    aircraft.push({ observation, segments: [], freshness });
  }

  aircraft.sort((a, b) => order(b.observation, a.observation)
    || a.observation.icao24.localeCompare(b.observation.icao24));
  // A trail is drawn only for an explicit selection.
  const chosen = selected ? aircraft.slice(0, 200).find(a => a.observation.icao24 === selected) : undefined;
  if (chosen) chosen.segments = trail(groups.get(chosen.observation.icao24)!);
  return {
    aircraft: aircraft.slice(0, 200),
    markerLimited: aircraft.length > 200,
    observedAircraft: groups.size,
  };
}
