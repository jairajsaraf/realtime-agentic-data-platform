"use client";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { deriveAircraft, type MapFrame } from "../lib/map-data";
import { reply } from "../lib/api";
import { name } from "../lib/display";
import AgentPanel from "./AgentPanel";
import AircraftCard from "./AircraftCard";
import AircraftList from "./AircraftList";
import MapPanel from "./MapPanel";
type Selection = { id: string; from: "list" | "map" | "select" };
export default function Workspace() {
    const [exploring, setExploring] = useState(false), [frame, setFrame] = useState<MapFrame | null>(null), [mapError, setMapError] = useState(""), [selection, setSelection] = useState<Selection | null>(null), [clock, setClock] = useState(Date.now()), [mapTick, setMapTick] = useState(0), [announce, setAnnounce] = useState("");
    const exploreButton = useRef<HTMLButtonElement>(null), mapTitle = useRef<HTMLHeadingElement>(null), mapRegion = useRef<HTMLDivElement>(null);
    // Focus handed back after the card closes. The element holding focus is captured when a frame arrives because a removed node fires no blur.
    const focusAfterClose = useRef<string | null | undefined>(undefined), closeToSelect = useRef(false), focusedBeforeFrame = useRef<Element | null>(null);
    const selectedId = selection?.id ?? null;
    const data = useMemo(() => frame ? deriveAircraft(frame, clock, selectedId) : { aircraft: [], markerLimited: false, observedAircraft: 0 }, [frame, clock, selectedId]);
    const aircraft = selectedId ? data.aircraft.find(a => a.observation.icao24 === selectedId) : undefined;
    const select = useCallback((id: string, from: Selection["from"]) => setSelection({ id, from }), []);
    const selectFromList = useCallback((id: string) => select(id, "list"), [select]);
    const close = useCallback(() => {
        closeToSelect.current = selection?.from === "select";
        focusAfterClose.current = closeToSelect.current ? null : selection ? selection.id : undefined;
        setSelection(null);
    }, [selection]);
    useEffect(() => { const timer = setInterval(() => setClock(Date.now()), 15000); return () => clearInterval(timer); }, []);
    // The chart leads at every width, so narrow screens poll too while the chart is on screen.
    useEffect(() => { let stopped = false, inFlight = false, failures = 0, timer: ReturnType<typeof setTimeout> | undefined; const controller = new AbortController(); const visible = () => document.visibilityState === "visible" && !!mapRegion.current && mapRegion.current.getBoundingClientRect().bottom > 0; async function update() { if (stopped || inFlight || !visible())
        return; inFlight = true; try {
        const value = await reply<MapFrame>(await fetch("/api/map", { cache: "no-store", signal: controller.signal }));
        if (!stopped) {
            focusedBeforeFrame.current = document.activeElement?.closest(".card, #aircraft-list li, #aircraft-list .group-head, #aircraft-list input") ?? null;
            setFrame(value);
            setMapError("");
            setClock(Date.now());
            failures = 0;
        }
    }
    catch (e) {
        if (!stopped) {
            setMapError(e instanceof Error ? e.message : "Map observations unavailable.");
            failures++;
        }
    }
    finally {
        inFlight = false;
        if (!stopped)
            timer = setTimeout(update, failures ? Math.min(120000, 30000 * 2 ** failures) : 30000);
    } } function visibility() { if (timer)
        clearTimeout(timer); if (visible())
        void update(); } document.addEventListener("visibilitychange", visibility); const observer = new IntersectionObserver(visibility); if (mapRegion.current)
        observer.observe(mapRegion.current); return () => { stopped = true; controller.abort(); if (timer)
        clearTimeout(timer); observer.disconnect(); document.removeEventListener("visibilitychange", visibility); }; }, [exploring, mapTick]);
    // A frame that removes the focused row or card would drop focus to the page; hand it to the list instead.
    useEffect(() => { const gone = focusedBeforeFrame.current; focusedBeforeFrame.current = null; if (gone && !gone.isConnected && document.activeElement === document.body) document.getElementById("aircraft-list")?.focus(); }, [frame]);
    // A new frame without the selected aircraft closes its card.
    useEffect(() => { if (selection && frame && !aircraft) setSelection(null); }, [selection, frame, aircraft]);
    useEffect(() => { if (selection || focusAfterClose.current === undefined) return; const id = focusAfterClose.current, toSelect = closeToSelect.current; focusAfterClose.current = undefined; closeToSelect.current = false; const el = id ? document.querySelector<HTMLElement>(`#aircraft-list [data-icao24="${id}"]`) : null; if (toSelect) document.querySelector<HTMLElement>(".aircraft-select select")?.focus(); if (!toSelect || document.activeElement === document.body) (el ?? document.getElementById("aircraft-list"))?.focus(); }, [selection]);
    // Keyed on the selection only: a poll or clock tick must not announce again or scroll the page back to the card.
    const latest = useRef(aircraft); useEffect(() => { latest.current = aircraft; });
    useEffect(() => { if (selection?.from !== "list" || !latest.current) return; setAnnounce(`Showing details for ${name(latest.current.observation)}`); if (window.matchMedia("(max-width:1099px)").matches) { const card = document.querySelector<HTMLElement>(".card"); if (card) { const r = card.getBoundingClientRect(), top = parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop) || 0; /* html scroll-padding-top, card.css */ const reduce = window.matchMedia("(prefers-reduced-motion:reduce)").matches; if (r.top < top || r.bottom > window.innerHeight) card.scrollIntoView({ block: r.height > window.innerHeight - top || r.top < top ? "start" : "nearest", behavior: reduce ? "auto" : "smooth" }); } } }, [selection]);
    useEffect(() => { if (exploring) mapTitle.current?.focus(); }, [exploring]);
    useEffect(() => { function escape(e: KeyboardEvent) { if (e.key !== "Escape") return; const t = e.target; const typing = t instanceof HTMLElement && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)); if (exploring) {
        setExploring(false);
        exploreButton.current?.focus();
    } else if (selection && !typing) close(); } document.addEventListener("keydown", escape); return () => document.removeEventListener("keydown", escape); }, [exploring, selection, close]);
    const toggleMap = useCallback(() => { setExploring(v => !v); if (exploring)
        exploreButton.current?.focus(); }, [exploring]);
    const onApproved = useCallback(() => setMapTick(t => t + 1), []);
    return <>
 <aside aria-label="About this platform" className="fine-print platform-line">Aircraft positions are ingested in micro-batches into an Apache Iceberg lakehouse, served by a read-only API, and queried by an AI agent. <Link href="/how-its-built">How It&apos;s Built</Link></aside>
 <main id="content" className={`console ${exploring ? "exploring" : ""}`}>
  <h1 className="sr-only">Live Map</h1>
  <AircraftList aircraft={data.aircraft} selected={selectedId} onSelect={selectFromList} emptyMessage={mapError || (!frame ? "Waiting for observation data…" : "No valid positions in this window.")}>
   {frame && frame.mode !== "opensky" && <p className="notice">Demo data is synthetic: 5 aircraft and 155 observations. Real OpenSky data is not used in this demo.</p>}
   {frame?.partial && <p className="notice">Partial read: sampled historical observations, not current fleet state.</p>}
   {data.markerLimited && <p className="notice">Only 200 aircraft markers are displayed.</p>}
   {mapError && frame && <p className="notice">Refresh failed. Previously fetched observations remain displayed: {mapError}</p>}
   {frame && <p className="fine-print">Trail segments connect observed samples. They do not establish a complete flown route.</p>}
  </AircraftList>
  <MapPanel frame={frame} aircraft={data.aircraft} selected={selectedId} exploring={exploring} onSelect={select} onToggleExplore={toggleMap} exploreButtonRef={exploreButton} mapTitleRef={mapTitle} mapRegionRef={mapRegion}/>
  {aircraft && frame && <AircraftCard aircraft={aircraft} frame={frame} focusHeading={selection?.from === "map"} onClose={close}/>}
  <AgentPanel exploring={exploring} onApproved={onApproved}/>
  <p className="sr-only" role="status">{announce}</p>
 </main>
</>;
}
