"use client";
import dynamic from "next/dynamic";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { deriveAircraft, type MapFrame } from "../lib/map-data";
const FlightMap = dynamic(() => import("./FlightMap"), { ssr: false, loading: () => <div className="map-loading">Loading map…</div> });
interface Status {
    status: string;
    mode: string;
    model_configured: boolean;
    busy: boolean;
}
interface Answer {
    answer: string;
    complete: boolean;
    error: string | null;
    turns: number;
    tokens: number | null;
    provenance: {
        endpoint: string;
        snapshot_id: string | null;
    }[];
    tool_events: {
        event: string;
        data: unknown;
    }[];
}
async function reply<T>(response: Response): Promise<T> {
    let body: any;
    try { body = await response.json(); } catch { throw new Error("The backend returned an invalid response."); }
    if (!response.ok) throw new Error(body?.detail?.message ?? "The backend is unavailable.");
    if (!body || typeof body !== "object") throw new Error("Invalid backend response.");
    if (response.url.endsWith("/api/map") && (!Array.isArray(body.observations) || !body.window || !["synthetic", "opensky"].includes(body.mode) || typeof body.partial !== "boolean" || (body.snapshot_id !== null && typeof body.snapshot_id !== "string") || body.observations.some((o: any) => !o || typeof o.icao24 !== "string" || typeof o.last_contact !== "number"))) throw new Error("Invalid map response.");
    if (response.url.endsWith("/api/ask") && (typeof body.answer !== "string" || !Array.isArray(body.provenance) || !Array.isArray(body.tool_events))) throw new Error("Invalid agent response.");
    return body;
}
const suggestions = ["How many distinct aircraft are represented in the data?", "What observations are available for DEMO03?", "Are there data-quality issues? Propose fixes without applying them."];
export default function Workspace({ embedUrl, publicUrl }: {
    embedUrl: string | null;
    publicUrl: string | null;
}) {
    const [exploring, setExploring] = useState(false), [question, setQuestion] = useState(suggestions[0]), [status, setStatus] = useState<Status | null>(null), [connection, setConnection] = useState("Connecting to the demo backend…"), [frame, setFrame] = useState<MapFrame | null>(null), [mapError, setMapError] = useState(""), [tileError, setTileError] = useState(false), [selected, setSelected] = useState<string | null>(null), [answer, setAnswer] = useState<Answer | null>(null), [running, setRunning] = useState(false), [error, setError] = useState(""), [showObservability, setShowObservability] = useState(false), [embedDelayed, setEmbedDelayed] = useState(false), [clock, setClock] = useState(Date.now()), [statusRetry, setStatusRetry] = useState(0);
    const exploreButton = useRef<HTMLButtonElement>(null), mapTitle = useRef<HTMLHeadingElement>(null), workspace = useRef<HTMLElement>(null), mapRegion = useRef<HTMLDivElement>(null);
    const failTiles = useCallback(() => setTileError(true), []), select = useCallback((id: string) => setSelected(id), []);
    const data = useMemo(() => frame ? deriveAircraft(frame, clock, selected) : { aircraft: [], markerLimited: false, observedAircraft: 0 }, [frame, clock, selected]);
    const aircraft = data.aircraft.find(a => a.observation.icao24 === selected) ?? data.aircraft[0];
    useEffect(() => { const timer = setInterval(() => setClock(Date.now()), 15000); return () => clearInterval(timer); }, []);
    useEffect(() => { let stopped = false, timer: ReturnType<typeof setTimeout>; const controller = new AbortController(); const deadline = Date.now() + 60000; async function check() { try {
        const s = await reply<Status>(await fetch("/api/status", { cache: "no-store", signal: controller.signal }));
        if (stopped)
            return;
        setStatus(s);
        setConnection(s.model_configured ? "Ready for a question" : "Model is not configured; the map remains available.");
        if (!s.model_configured && Date.now() < deadline)
            timer = setTimeout(check, 5000);
    }
    catch {
        if (stopped)
            return;
        setConnection("Backend starting or unavailable. No model request has been submitted.");
        if (Date.now() < deadline)
            timer = setTimeout(check, 5000);
    } } void check(); return () => { stopped = true; clearTimeout(timer); controller.abort(); }; }, [statusRetry]);
    useEffect(() => { let stopped = false, inFlight = false, failures = 0, timer: ReturnType<typeof setTimeout> | undefined; const controller = new AbortController(); const visible = () => document.visibilityState === "visible" && (!matchMedia("(max-width:760px)").matches || exploring) && !!mapRegion.current && mapRegion.current.getBoundingClientRect().bottom > 0; async function update() { if (stopped || inFlight || !visible())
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
        clearTimeout(timer); observer.disconnect(); document.removeEventListener("visibilitychange", visibility); }; }, [exploring]);
    useEffect(() => { if (workspace.current)
        workspace.current.inert = exploring; if (exploring)
        mapTitle.current?.focus(); function escape(e: KeyboardEvent) { if (e.key === "Escape" && exploring) {
        setExploring(false);
        exploreButton.current?.focus();
    } } document.addEventListener("keydown", escape); return () => document.removeEventListener("keydown", escape); }, [exploring]);
    useEffect(() => { if (!showObservability) {
        setEmbedDelayed(false);
        return;
    } const timer = setTimeout(() => setEmbedDelayed(true), 10000); return () => clearTimeout(timer); }, [showObservability]);
    function toggleMap() { setExploring(v => !v); if (exploring)
        exploreButton.current?.focus(); }
    async function ask(e: React.FormEvent) { e.preventDefault(); if (running)
        return; setRunning(true); setError(""); setAnswer(null); try {
        setAnswer(await reply<Answer>(await fetch("/api/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question }), signal: AbortSignal.timeout(245000) })));
    }
    catch (e) {
        setError(e instanceof Error ? e.message : "Request failed. It has not been retried.");
    }
    finally {
        setRunning(false);
    } }
    return <><header className="header"><a className="brand" href="/" aria-label="RTDP aviation workspace"><span className="brand-symbol" aria-hidden="true">↗</span><span><strong>RTDP</strong><span className="brand-name"> / Aviation workspace</span><small>A read-only agent over an Apache Iceberg lakehouse</small></span></a><nav aria-label="Workspace"><a className="source-link" href="https://github.com/jairajsaraf/realtime-agentic-data-platform" target="_blank" rel="noreferrer">View source ↗</a><span className="mode-pill">{frame?.mode === "opensky" ? "OPENSKY OBSERVATIONS" : "SYNTHETIC DEMO"}</span><button className="button" ref={exploreButton} onClick={toggleMap}>{exploring ? "← Back to agent" : "Explore map ⌖"}</button></nav></header>
 <main className={`stage ${exploring ? "exploring" : ""}`}><div className="map-region" ref={mapRegion}><FlightMap aircraft={data.aircraft} selected={aircraft?.observation.icao24 ?? null} exploring={exploring} onSelect={select} onFailure={failTiles}/></div><div className="map-wash"/>
 <div className="map-heading" hidden={!exploring}><h2 ref={mapTitle} tabIndex={-1}>Explore observations</h2><p>Use the aircraft list or select a map marker.</p></div>
 <section className="agent-content" ref={workspace} hidden={exploring}><p className="eyebrow">An agent. An atlas. An audit trail.</p><h1>Explore the sky.<br /><em>Question the data.</em></h1><p className="intro">Ask about aircraft observations. Follow the answer back to the API and snapshot that supports it.</p><div className="panel"><div className="panel-title">Agent workspace <span>READ-ONLY</span></div><form onSubmit={ask} className="composer"><label htmlFor="question">What would you like to know?</label><textarea id="question" maxLength={2000} required value={question} onChange={e => setQuestion(e.target.value)} aria-describedby="connection"/><div className="composer-footer"><span>Independent questions.<br />No changes to data or ingestion.</span><button className="button primary" disabled={running || !status?.model_configured}>{running ? "Agent running…" : "Ask agent ↗"}</button></div><p id="connection" className="connection" role="status">{running ? "The agent is working. Tool evidence will appear with the completed answer." : connection}</p>{!status?.model_configured && <button type="button" onClick={() => setStatusRetry(v => v + 1)}>Retry connection</button>}</form><div className="suggestions">{suggestions.map((s, i) => <button key={s} onClick={() => setQuestion(s)} type="button">{["Count aircraft", "Inspect DEMO03", "Diagnose quality"][i]}</button>)}</div>{error && <p className="error" role="alert">{error}</p>}{answer && <section className="answer" aria-live="polite"><div className="eyebrow">{answer.complete ? "Answer" : "Incomplete answer"}</div><p className="answer-copy">{answer.answer}</p>{answer.error && <p className="error">{answer.error}</p>}<div className="source-strip">{answer.provenance.length ? answer.provenance.map((p, i) => <div key={i}>{p.endpoint}{p.snapshot_id ? ` · snapshot ${p.snapshot_id}` : ""}</div>) : "No tool provenance returned."}</div><details><summary>Inspect executed tools and evidence</summary>{answer.tool_events.map((event, i) => <div key={i}><strong>{event.event}</strong><pre>{JSON.stringify(event.data, null, 2)}</pre></div>)}<p className="fine-print">{answer.turns} model turns{answer.tokens !== null ? ` · ${answer.tokens} reported tokens` : " · Token usage not reported"}. Data-quality diagnosis is limited to the sampled window and row cap.</p></details></section>}</div>
 <section className="panel observability"><div className="obs-header"><div><strong>System observability <span>/ Datadog</span></strong><small>Service activity, separate from answer correctness</small></div><button className="switch" type="button" role="switch" aria-checked={showObservability} aria-label="Show system observability" aria-controls="datadog" onClick={() => setShowObservability(v => !v)}><span /></button></div>{showObservability && <div id="datadog" className="obs-body">{embedUrl ? <><iframe title="RTDP live Datadog dashboard" src={embedUrl} loading="lazy" sandbox="allow-scripts allow-same-origin allow-popups" referrerPolicy="strict-origin-when-cross-origin"/>{embedDelayed && <p>If the dashboard has not appeared, it may be blocked, expired, or unsupported by this browser.</p>}</> : <p>The live dashboard is not configured. No telemetry data is being substituted.</p>}{publicUrl && <a href={publicUrl} target="_blank" rel="noreferrer">Open the public dashboard ↗</a>}<p>HTTP failures do not measure answer correctness.</p></div>}</section></section>
 <aside className="panel aircraft-panel"><p className="eyebrow">{frame?.mode === "synthetic" ? "Historical synthetic observations" : frame?.partial ? "Incomplete observation sample" : "Last observed within this window"}</p>{aircraft ? <><h2>{aircraft.observation.callsign?.trim() || aircraft.observation.icao24}</h2><code>{aircraft.observation.icao24}</code><dl><div><dt>Position</dt><dd>{aircraft.observation.latitude?.toFixed(3)}°, {aircraft.observation.longitude?.toFixed(3)}°</dd></div><div><dt>Position updated</dt><dd>{aircraft.observation.time_position === null ? "Unknown" : new Date(aircraft.observation.time_position * 1000).toISOString()}</dd></div><div><dt>Freshness</dt><dd>{aircraft.freshness}</dd></div><div><dt>Snapshot</dt><dd>{frame?.snapshot_id ?? "Unavailable"}</dd></div></dl></> : <p>{mapError || (!frame ? "Waiting for observation data…" : "No valid positions in this window.")}</p>}{exploring && <label className="aircraft-select">Select aircraft<select value={aircraft?.observation.icao24 ?? ""} onChange={e => select(e.target.value)}>{data.aircraft.map(a => <option value={a.observation.icao24} key={a.observation.icao24}>{a.observation.callsign?.trim() || a.observation.icao24}</option>)}</select></label>}<p className="fine-print">Segments connect observed samples. They do not establish a complete flown route.</p>{frame && <p className="fine-print">{frame.observations.length} observations · {data.observedAircraft} observed aircraft<br />{frame.window.start} — {frame.window.end}</p>}{frame?.partial && <p className="warning">Partial read: sampled historical observations, not current fleet state.</p>}{data.markerLimited && <p className="warning">Only 200 aircraft markers are displayed.</p>}{tileError && <p className="warning">Some map tiles are unavailable. The agent and observation details remain usable.</p>}{mapError && frame && <p className="warning">Refresh failed. Previously fetched observations remain displayed: {mapError}</p>}</aside>
 <div className="map-legend"><span className="legend-dot"/> {frame?.mode === "opensky" ? "Observed positions" : "Synthetic observations"}<span className="legend-line"/> Selected observed trail</div></main></>;
}
