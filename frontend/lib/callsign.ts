import airlines from "./airlines.json";

export interface CallsignGroup { key: string; kind: "prefix" | "other" | "none"; code: string | null; name: string | null; label: string }

const DEFAULT_NAMES: Record<string, string> = airlines.names;
const PREFIX = /^[A-Z]{3}[0-9][0-9A-Z]{0,4}$/;

export const AIRLINE_SOURCE: { retrieved: string; license: string; url: string } = {
  retrieved: airlines.source.retrieved,
  license: airlines.source.license,
  url: airlines.source.url,
};

export function callsignGroup(callsign: string | null, names: Record<string, string> = DEFAULT_NAMES): CallsignGroup {
  const c = (callsign ?? "").trim().toUpperCase();
  if (!c) return { key: "none", kind: "none", code: null, name: null, label: "No Callsign" };
  if (!PREFIX.test(c)) return { key: "other", kind: "other", code: null, name: null, label: "Other Callsigns" };
  const code = c.slice(0, 3);
  const name = Object.hasOwn(names, code) ? names[code] : null;
  return { key: "prefix:" + code, kind: "prefix", code, name, label: name ? `${name} · ${code}` : `ICAO Prefix ${code}` };
}

export function groupAircraft<T extends { observation: { callsign: string | null } }>(
  items: T[],
  names: Record<string, string> = DEFAULT_NAMES,
): { group: CallsignGroup; items: T[] }[] {
  const map = new Map<string, { group: CallsignGroup; items: T[] }>();
  for (const item of items) {
    const group = callsignGroup(item.observation.callsign, names);
    const entry = map.get(group.key);
    if (entry) entry.items.push(item);
    else map.set(group.key, { group, items: [item] });
  }
  const rank = { prefix: 0, other: 1, none: 2 };
  return [...map.values()].sort(
    (a, b) =>
      rank[a.group.kind] - rank[b.group.kind] ||
      (a.group.kind === "prefix" ? b.items.length - a.items.length || (a.group.code! < b.group.code! ? -1 : 1) : 0),
  );
}
