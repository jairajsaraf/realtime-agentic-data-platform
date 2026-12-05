"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import type { Aircraft } from "../lib/map-data";
import { name, track } from "../lib/display";
import { AIRLINE_SOURCE, callsignGroup, groupAircraft } from "../lib/callsign";
export default function AircraftList({ aircraft, selected, onSelect, emptyMessage, lead, children }: {
    aircraft: Aircraft[];
    selected: string | null;
    onSelect: (icao24: string) => void;
    emptyMessage: string;
    lead?: React.ReactNode;
    children?: React.ReactNode;
}) {
    const [opened, setOpened] = useState<Record<string, boolean>>({}), [query, setQuery] = useState("");
    const q = query.trim().toLowerCase();
    const shown = useMemo(() => q ? aircraft.filter(a => (a.observation.callsign ?? "").trim().toLowerCase().includes(q) || a.observation.icao24.toLowerCase().includes(q)) : aircraft, [aircraft, q]);
    // When every aircraft is in the "other" group, "Other" names nothing, so the heading says what it holds.
    const lone = aircraft.length > 0 && aircraft.every(a => callsignGroup(a.observation.callsign).kind === "other");
    const groups = useMemo(() => groupAircraft(shown).map(g => lone && g.group.kind === "other" ? { ...g, group: { ...g.group, label: "All Callsigns" } } : g), [shown, lone]);
    // The selected aircraft's group opens whenever the selection changes, from any source. Keyed on the selection only so a poll never reopens a group the visitor closed.
    const latest = useRef(aircraft); useEffect(() => { latest.current = aircraft; });
    useEffect(() => { const a = selected ? latest.current.find(x => x.observation.icao24 === selected) : undefined; if (a) { const key = callsignGroup(a.observation.callsign).key; setOpened(o => ({ ...o, [key]: true })); } }, [selected]);
    // The largest group (ties: first in order) opens once, when groups first appear; later polls never re-derive it.
    const seeded = useRef(false);
    useEffect(() => { if (seeded.current || q || groups.length === 0) return; seeded.current = true; const big = groups.reduce((m, g) => g.items.length > m.items.length ? g : m), key = big.group.key; setOpened(o => ({ [key]: true, ...o })); }, [groups, q]);
    const isOpen = (key: string) => q ? true : opened[key] ?? false;
    return <section className="fleet" id="aircraft-list" tabIndex={-1} aria-labelledby="aircraft-title">
   <div className="panel-head"><h2 id="aircraft-title">Aircraft</h2><span className="count data" aria-hidden={q ? true : undefined}>{q ? `${shown.length} of ${aircraft.length}` : aircraft.length}</span></div>
   {lead}
   <p className="fine-print">Select an aircraft to inspect it on the map.</p>
   {aircraft.length === 0 ? <p className="empty">{emptyMessage}</p> : <>
    <label className="fleet-find"><span>Find callsign or ICAO24</span><input type="search" placeholder="e.g. UAL123 or 4b1805" value={query} onChange={e => setQuery(e.target.value)} autoComplete="off" spellCheck={false}/></label>
    <p className="fine-print">Grouped by the first three letters of the callsign.</p>
    <div role="status">{q && <span className="sr-only">{`${shown.length} of ${aircraft.length} aircraft`}</span>}{groups.length === 0 && <p className="empty">{`No aircraft match "${query.trim()}".`}</p>}</div>
    <div className="fleet-groups region-scroll">
     {groups.map(({ group, items }) => { const open = isOpen(group.key), id = `group-${group.key.replace(/\W/g, "-")}`; return <div key={group.key} className="fleet-group">
      <button type="button" className="group-head" aria-expanded={open} aria-controls={id} aria-disabled={q ? true : undefined} onClick={e => { e.currentTarget.focus(); if (!q) setOpened(o => ({ ...o, [group.key]: !open })); }}><span className="group-label">{group.label}</span><span className="data group-count">{items.length}</span><span className="sr-only"> aircraft</span><span className="chev" aria-hidden="true">›</span></button>
      <ul id={id} className="fleet-list" hidden={!open}>{open && items.map(a => { const o = a.observation, on = o.icao24 === selected; return <li key={o.icao24}><button type="button" aria-label={`${name(o)}, ${track(o.true_track)}`} aria-pressed={on} className={on ? "on" : ""} data-icao24={o.icao24} onClick={() => onSelect(o.icao24)}><span className="fl-name">{name(o)}</span><span className="data">{track(o.true_track)}</span><span className="go" aria-hidden="true">›</span></button></li>; })}</ul>
     </div>; })}
    </div></>}
   {children}
   {aircraft.length > 0 && <p className="fine-print credit">Airline names from <a href={AIRLINE_SOURCE.url} target="_blank" rel="noreferrer">Wikidata</a> (CC0), retrieved {AIRLINE_SOURCE.retrieved}.</p>}
  </section>;
}
