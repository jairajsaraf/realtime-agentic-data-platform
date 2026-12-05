"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { deriveAircraft, type MapFrame } from "../lib/map-data";
import { reply } from "../lib/api";
import { name } from "../lib/display";
import AgentPanel from "./AgentPanel";
import AircraftCard from "./AircraftCard";
import AircraftList from "./AircraftList";
import BuildSteps from "./BuildSteps";
import LatestObservations from "./LatestObservations";
import MapPanel from "./MapPanel";
import ThemeToggle from "./ThemeToggle";
export default function Workspace({ embedUrl, publicUrl }: {
    embedUrl: string | null;
    publicUrl: string | null;
}) {
    const [exploring, setExploring] = useState(false), [frame, setFrame] = useState<MapFrame | null>(null), [mapError, setMapError] = useState(""), [tileError, setTileError] = useState(false), [selected, setSelected] = useState<string | null>(null), [clock, setClock] = useState(Date.now()), [mapTick, setMapTick] = useState(0);
    const exploreButton = useRef<HTMLButtonElement>(null), mapTitle = useRef<HTMLHeadingElement>(null), mapRegion = useRef<HTMLDivElement>(null);
    const failTiles = useCallback(() => setTileError(true), []), select = useCallback((id: string) => setSelected(id), []);
    const data = useMemo(() => frame ? deriveAircraft(frame, clock, selected) : { aircraft: [], markerLimited: false, observedAircraft: 0 }, [frame, clock, selected]);
    const aircraft = data.aircraft.find(a => a.observation.icao24 === selected) ?? data.aircraft[0];
    const current = aircraft?.observation.icao24 ?? null;
    useEffect(() => { const timer = setInterval(() => setClock(Date.now()), 15000); return () => clearInterval(timer); }, []);
    // The chart leads at every width, so narrow screens poll too while the chart is on screen.
    useEffect(() => { let stopped = false, inFlight = false, failures = 0, timer: ReturnType<typeof setTimeout> | undefined; const controller = new AbortController(); const visible = () => document.visibilityState === "visible" && !!mapRegion.current && mapRegion.current.getBoundingClientRect().bottom > 0; async function update() { if (stopped || inFlight || !visible())
        return; inFlight = true; try {
        const value = await reply<MapFrame>(await fetch("/api/map", { cache: "no-store", signal: controller.signal }));
        if (!stopped) {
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
    useEffect(() => { if (exploring)
        mapTitle.current?.focus(); function escape(e: KeyboardEvent) { if (e.key === "Escape" && exploring) {
        setExploring(false);
        exploreButton.current?.focus();
    } } document.addEventListener("keydown", escape); return () => document.removeEventListener("keydown", escape); }, [exploring]);
    function toggleMap() { setExploring(v => !v); if (exploring)
        exploreButton.current?.focus(); }
    const onApproved = useCallback(() => setMapTick(t => t + 1), []);
    return <div className="app">
 <header className="topbar">
  <h1 className="brand-h"><a className="brand" href="/"><span className="brand-mark" aria-hidden="true"><svg viewBox="0 0 24 24" width="18" height="18"><path d="M12 2.5 14.6 9 21.5 12.5v2L14 12.6V18l2.4 2v1.5L12 20.3l-4.4 1.2V20l2.4-2v-5.4L2.5 14.5v-2L9.4 9z" fill="currentColor"/></svg></span><span><strong>RTDP</strong><span className="brand-name"> / Aviation workspace</span></span></a></h1>
  <div className="topbar-actions">
   <ThemeToggle/>
   <span className="mode-pill">{frame?.mode === "opensky" ? "OpenSky observations" : "Synthetic data"}</span>
   <button className="button" ref={exploreButton} onClick={toggleMap}>{exploring ? "Back to console" : "Explore map"}</button>
   <a className="source-link" href="https://github.com/jairajsaraf/realtime-agentic-data-platform" target="_blank" rel="noreferrer">Source on GitHub</a>
  </div>
 </header>
 <main className={`console ${exploring ? "exploring" : ""}`}>
  <div className="about" hidden={exploring}>
   {frame?.mode !== "opensky" && <p className="site-notice">Demo data is synthetic: 5 aircraft and 155 observations. Real OpenSky data is not used in this demo.</p>}
   <BuildSteps/>
  </div>
  {/* DOM order puts the agent first after the static intro for keyboard users; the grid places it visually. */}
  <AgentPanel embedUrl={embedUrl} publicUrl={publicUrl} exploring={exploring} onApproved={onApproved}/>
  <section className="fleet" aria-labelledby="fleet-title">
   <div className="panel-head"><h2 id="fleet-title">Aircraft</h2><span className="count data">{data.aircraft.length}</span></div>
   <AircraftList aircraft={data.aircraft} current={current} onSelect={select}/>
   {aircraft ? <AircraftCard aircraft={aircraft} samples={frame?.observations.filter(o => o.icao24 === current).length ?? 0}/> : <p className="empty">{mapError || (!frame ? "Waiting for observation data…" : "No valid positions in this window.")}</p>}
   {exploring && <label className="aircraft-select">Select aircraft<select value={current ?? ""} onChange={e => select(e.target.value)}>{data.aircraft.map(a => <option value={a.observation.icao24} key={a.observation.icao24}>{name(a.observation)}</option>)}</select></label>}
   {frame?.partial && <p className="notice">Partial read: sampled historical observations, not current fleet state.</p>}
   {data.markerLimited && <p className="notice">Only 200 aircraft markers are displayed.</p>}
   {mapError && frame && <p className="notice">Refresh failed. Previously fetched observations remain displayed: {mapError}</p>}
   <p className="fine-print">Trail segments connect observed samples. They do not establish a complete flown route.</p>
  </section>
  <MapPanel aircraft={data.aircraft} current={current} frame={frame} exploring={exploring} tileError={tileError} onSelect={select} onFailure={failTiles} regionRef={mapRegion} titleRef={mapTitle}/>
  <LatestObservations frame={frame} current={current}/>
 </main>
</div>;
}
