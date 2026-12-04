"use client";
import dynamic from "next/dynamic";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { deriveAircraft, type MapFrame } from "../lib/map-data";
import { sseParser } from "../lib/sse";
const FlightMap = dynamic(() => import("./FlightMap"), { ssr: false, loading: () => <div className="map-loading">Loading map…</div> });
interface Status {
    status: string;
    mode: string;
    model_configured: boolean;
    busy: boolean;
}
interface Proposal {
    id: string;
    action: string;
    description: string;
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
    proposal?: Proposal | null;
}
const validProposal = (p: any): Proposal | null => p && typeof p.id === "string" && typeof p.action === "string" && typeof p.description === "string" ? { id: p.id, action: p.action, description: p.description } : null;
async function reply<T>(response: Response): Promise<T> {
    let body: any;
    try { body = await response.json(); } catch { throw new Error("The backend returned an invalid response."); }
    if (!response.ok) throw new Error(body?.detail?.message ?? "The backend is unavailable.");
    if (!body || typeof body !== "object") throw new Error("Invalid backend response.");
    if (response.url.endsWith("/api/map") && (!Array.isArray(body.observations) || !body.window || !["synthetic", "opensky"].includes(body.mode) || typeof body.partial !== "boolean" || (body.snapshot_id !== null && typeof body.snapshot_id !== "string") || body.observations.some((o: any) => !o || typeof o.icao24 !== "string" || typeof o.last_contact !== "number"))) throw new Error("Invalid map response.");
    if (/\/api\/ask(\/decision)?$/.test(response.url) && (typeof body.answer !== "string" || !Array.isArray(body.provenance) || !Array.isArray(body.tool_events))) throw new Error("Invalid agent response.");
    return body;
}
const suggestions = ["How many distinct aircraft are represented in the data?", "What observations are available for DEMO03?", "Are there data-quality issues? Propose fixes without applying them."];
const pipeline = [["Iceberg lakehouse", "Catalog-backed bronze table"], ["Read API", "Read-only FastAPI over the table"], ["Micro-batch ingestion", "Near-real-time appends, not streaming"], ["Agent", "Calls the read API as its tools, plus a docs search"], ["Operations", "Docker image, OpenTelemetry spans"]];
const SESSION_KEY = "rtdp-demo-session";
const store = (id?: string | null) => { try { if (id) sessionStorage.setItem(SESSION_KEY, id); else if (id === null) sessionStorage.removeItem(SESSION_KEY); return sessionStorage.getItem(SESSION_KEY); } catch { return null; } };
const utc = (seconds: number | null) => seconds === null ? "Unknown" : new Date(seconds * 1000).toISOString().slice(11, 19);
const utcIso = (iso: string) => { const d = new Date(iso); return Number.isNaN(d.getTime()) ? iso : d.toISOString().slice(11, 16); };
const deg = (v: number | null | undefined, digits = 3) => typeof v === "number" && Number.isFinite(v) ? v.toFixed(digits) : "—";
const track = (v: number | null) => typeof v === "number" && Number.isFinite(v) ? `${String(Math.round(((v % 360) + 360) % 360)).padStart(3, "0")}°` : "None";
const name = (o: { callsign: string | null; icao24: string }) => o.callsign?.trim() || o.icao24;
export default function Workspace({ embedUrl, publicUrl }: {
    embedUrl: string | null;
    publicUrl: string | null;
}) {
    const [exploring, setExploring] = useState(false), [question, setQuestion] = useState(suggestions[0]), [status, setStatus] = useState<Status | null>(null), [connection, setConnection] = useState("Connecting to the demo backend…"), [frame, setFrame] = useState<MapFrame | null>(null), [mapError, setMapError] = useState(""), [tileError, setTileError] = useState(false), [selected, setSelected] = useState<string | null>(null), [answer, setAnswer] = useState<Answer | null>(null), [running, setRunning] = useState(false), [error, setError] = useState(""), [showObservability, setShowObservability] = useState(false), [embedDelayed, setEmbedDelayed] = useState(false), [clock, setClock] = useState(Date.now()), [statusRetry, setStatusRetry] = useState(0), [asked, setAsked] = useState(""), [draft, setDraft] = useState({ turn: -1, text: "" }), [live, setLive] = useState<{ kind: string; data: unknown }[]>([]), [hasSession, setHasSession] = useState(false), [proposal, setProposal] = useState<Proposal | null>(null), [deciding, setDeciding] = useState(false), [mapTick, setMapTick] = useState(0);
    const exploreButton = useRef<HTMLButtonElement>(null), mapTitle = useRef<HTMLHeadingElement>(null), workspace = useRef<HTMLElement>(null), mapRegion = useRef<HTMLDivElement>(null), deciderBusy = useRef(false);
    const failTiles = useCallback(() => setTileError(true), []), select = useCallback((id: string) => setSelected(id), []);
    const data = useMemo(() => frame ? deriveAircraft(frame, clock, selected) : { aircraft: [], markerLimited: false, observedAircraft: 0 }, [frame, clock, selected]);
    const aircraft = data.aircraft.find(a => a.observation.icao24 === selected) ?? data.aircraft[0];
    const current = aircraft?.observation.icao24 ?? null;
    const feed = useMemo(() => frame ? [...frame.observations].sort((a, b) => b.last_contact - a.last_contact || a.icao24.localeCompare(b.icao24)).slice(0, 12) : [], [frame]);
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
    useEffect(() => setHasSession(!!store()), []);
    function newConversation() { store(null); setHasSession(false); setAsked(""); setAnswer(null); setProposal(null); setError(""); }
    function toggleMap() { setExploring(v => !v); if (exploring)
        exploreButton.current?.focus(); }
    async function ask(e: React.FormEvent) { e.preventDefault(); if (running)
        return; setAsked(question); setRunning(true); setError(""); setAnswer(null); setProposal(null); setDraft({ turn: -1, text: "" }); setLive([]); let reader: ReadableStreamDefaultReader<Uint8Array> | undefined; try {
        const response = await fetch("/api/ask", { method: "POST", headers: { "Content-Type": "application/json", Accept: "text/event-stream", "X-Demo-Session": store() ?? "new" }, body: JSON.stringify({ question }), signal: AbortSignal.timeout(245000) });
        const sid = response.headers.get("x-demo-session"); if (response.status === 409) { const d = (await response.clone().json().catch(() => null))?.detail; if (d?.code === "decision_pending") { setProposal(validProposal(d.proposal)); if (sid) store(sid); } else store(null); } else if (sid) store(sid); setHasSession(!!store());
        if (!(response.headers.get("content-type") ?? "").startsWith("text/event-stream") || !response.body) { setAnswer(await reply<Answer>(response)); return; }
        reader = response.body.getReader(); const decoder = new TextDecoder(); let finished = false;
        const handle = (kind: string, raw: string) => {
            if (finished) return; let data: any; try { data = JSON.parse(raw); } catch { return; }
            if (kind === "tool_call" || kind === "tool_result") { setDraft({ turn: -1, text: "" }); setLive(l => [...l, { kind, data }]); }
            else if (kind === "text" && typeof data?.text === "string") setDraft(d => d.turn === data.turn ? { turn: d.turn, text: d.text + data.text } : { turn: data.turn, text: data.text });
            else if (kind === "done") { finished = true; if (!data || typeof data.answer !== "string" || !Array.isArray(data.provenance) || !Array.isArray(data.tool_events)) setError("Invalid agent response."); else { setAnswer(data); setProposal(validProposal(data.proposal)); } }
            else if (kind === "proposal") setProposal(validProposal(data));
            else if (kind === "error") { finished = true; setError(typeof data?.detail?.message === "string" ? data.detail.message : "The model request failed."); }
        };
        const feed = sseParser(handle);
        while (!finished) { const { value, done } = await reader.read(); feed(done ? decoder.decode() : decoder.decode(value, { stream: true }), done); if (done) break; }
        if (!finished) setError("The connection closed before the answer arrived. It has not been retried.");
    }
    catch (e) {
        setError(reader ? "The connection closed before the answer arrived. It has not been retried." : e instanceof Error ? e.message : "Request failed. It has not been retried.");
    }
    finally {
        void reader?.cancel().catch(() => {}); setDraft({ turn: -1, text: "" }); setLive([]); setRunning(false);
    } }
    async function decide(decision: "approve" | "reject") { if (!proposal || deciderBusy.current) return; deciderBusy.current = true; setDeciding(true); setError(""); try {
        const response = await fetch("/api/ask/decision", { method: "POST", headers: { "Content-Type": "application/json", "X-Demo-Session": store() ?? "" }, body: JSON.stringify({ proposal_id: proposal.id, decision }), signal: AbortSignal.timeout(245000) });
        const sid = response.headers.get("x-demo-session"); if (sid) store(sid); setHasSession(!!store());
        if (!response.ok && ![429, 503].includes(response.status)) setProposal(null);
        const body = await reply<Answer>(response); setAnswer(body); setProposal(validProposal(body.proposal)); if (decision === "approve") setMapTick(t => t + 1);
    }
    catch (e) { setError(e instanceof Error ? e.message : "Request failed. It has not been retried."); }
    finally { deciderBusy.current = false; setDeciding(false); } }
    return <div className="app">
 <header className="topbar">
  <h1 className="brand-h"><a className="brand" href="/"><span className="brand-mark" aria-hidden="true"><svg viewBox="0 0 24 24" width="18" height="18"><path d="M12 2.5 14.6 9 21.5 12.5v2L14 12.6V18l2.4 2v1.5L12 20.3l-4.4 1.2V20l2.4-2v-5.4L2.5 14.5v-2L9.4 9z" fill="currentColor"/></svg></span><span><strong>RTDP</strong><span className="brand-name"> / Aviation workspace</span></span></a></h1>
  <div className="topbar-actions">
   <span className="mode-pill">{frame?.mode === "opensky" ? "OpenSky observations" : "Synthetic data"}</span>
   <button className="button" ref={exploreButton} onClick={toggleMap}>{exploring ? "Back to console" : "Explore map"}</button>
   <a className="source-link" href="https://github.com/jairajsaraf/realtime-agentic-data-platform" target="_blank" rel="noreferrer">Source on GitHub</a>
  </div>
 </header>
 <main className={`console ${exploring ? "exploring" : ""}`}>
  <div className="about" hidden={exploring}>
   {frame?.mode !== "opensky" && <p className="site-notice">Demo data is synthetic: 5 aircraft and 155 observations. Real OpenSky data is not used in this demo.</p>}
   <section className="build" aria-labelledby="build-title"><h2 id="build-title">How it is built</h2><ol>{pipeline.map(([step, fact]) => <li key={step}><strong>{step}</strong><span>{fact}</span></li>)}</ol></section>
  </div>
  {/* DOM order puts the agent first after the static intro for keyboard users; the grid places it visually. */}
  <section className="dock" id="agent" ref={workspace} hidden={exploring} aria-labelledby="agent-title">
   <div className="panel-head"><h2 id="agent-title">Agent</h2><span className="badge">Read-only</span></div>
   <p className="dock-intro">Answers by calling the read API as tools, plus a search of the project docs. Each answer lists the endpoints it called and, when the API reports one, the Iceberg snapshot id it read. It can propose fixes or a map refresh; nothing runs unless you approve it.</p>
   <form onSubmit={ask} className="composer">
    <label htmlFor="question">What would you like to know?</label>
    <textarea id="question" maxLength={2000} required value={question} onChange={e => setQuestion(e.target.value)} aria-describedby="connection"/>
    <div className="suggestions">{suggestions.map((s, i) => <button key={s} onClick={() => setQuestion(s)} type="button" aria-pressed={question === s}>{["Count aircraft", "Inspect DEMO03", "Diagnose quality"][i]}</button>)}</div>
    <div className="composer-footer">
     <p id="connection" className={`connection ${status?.model_configured ? "ok" : "wait"}`} role="status">{running ? "The agent is working. Tool calls and draft text appear as they happen." : proposal ? "Approve or reject the proposed action first." : connection}</p>
     <button className="button primary" disabled={running || !!proposal || !status?.model_configured}>{running ? "Agent running…" : "Ask agent"}</button>
    </div>
    {hasSession && !running && <p className="fine-print">Follow-up questions remember this conversation in this tab. <button type="button" className="button" onClick={newConversation}>New conversation</button></p>}
    {!status?.model_configured && <button type="button" className="button retry" onClick={() => setStatusRetry(v => v + 1)}>Retry connection</button>}
   </form>
   {asked && <p className="asked"><span className="speaker">You asked</span>{asked}</p>}
   {error && <p className="error" role="alert">{error}</p>}
   {running && live.length > 0 && <div className="term" role="group" aria-label="Live tool log" aria-live="polite"><div className="term-bar">live tool log</div><div className="term-body">{live.map((l, i) => <div key={i} className="term-entry"><div className="term-line"><span className="term-prompt" aria-hidden="true">$</span> <strong>{l.kind}</strong></div><pre>{JSON.stringify(l.data, null, 2)}</pre></div>)}</div></div>}
   {running && draft.text && <section className="answer" aria-live="polite"><h3 className="speaker">Drafting…</h3><p className="meta">Draft only, not yet the answer.</p><p className="answer-copy">{draft.text}</p></section>}
   {answer && <section className="answer" aria-live="polite">
    <h3 className="speaker">{answer.complete ? "Agent answer" : "Incomplete answer"}</h3>
    <p className="answer-copy">{answer.answer}</p>
    {answer.error && <p className="error">{answer.error}</p>}
    <div className="sources"><span className="sources-label">Sources</span>{answer.provenance.length ? <ul>{answer.provenance.map((p, i) => { const m = /^([A-Z]+)\s+(.*)$/.exec(p.endpoint); return <li key={i} className="chip">{m ? <><b>{m[1]}</b><code>{m[2]}</code></> : <code>{p.endpoint}</code>}{p.snapshot_id && <span className="snap">snapshot <code>{p.snapshot_id}</code></span>}</li>; })}</ul> : <span className="none">No tool provenance returned.</span>}</div>
    <p className="meta">{answer.turns} model {answer.turns === 1 ? "turn" : "turns"}, {answer.tokens !== null ? `${answer.tokens} reported tokens` : "token usage not reported"}</p>
    {/* Opening the log scrolls it into the dock's view, so the evidence is not left below the fold. */}
    <details className="evidence" onToggle={e => { if (e.currentTarget.open) e.currentTarget.scrollIntoView({ block: "nearest" }); }}><summary>Inspect executed tools and evidence</summary><div className="term" role="group" aria-label="Tool log"><div className="term-bar">tool log: {answer.tool_events.length} {answer.tool_events.length === 1 ? "event" : "events"}</div><div className="term-body">{answer.tool_events.map((event, i) => <div key={i} className="term-entry"><div className="term-line"><span className="term-prompt" aria-hidden="true">$</span> <strong>{event.event}</strong></div><pre>{JSON.stringify(event.data, null, 2)}</pre></div>)}</div></div><p className="fine-print">Data-quality diagnosis is limited to the sampled window and row cap.</p></details>
   </section>}
   {proposal && !running && <section className="answer" aria-labelledby="proposal-title">
    <h3 className="speaker" id="proposal-title">Proposed action</h3>
    <p className="answer-copy">{proposal.description}</p>
    <p className="fine-print">It runs only if you approve. Rejecting runs nothing.</p>
    <div className="composer-footer"><button type="button" className="button primary" disabled={deciding} onClick={() => void decide("approve")}>Approve</button><button type="button" className="button" disabled={deciding} onClick={() => void decide("reject")}>Reject</button></div>
    {deciding && <p className="fine-print" role="status">Sending your decision…</p>}
   </section>}
   <section className="observability"><div className="obs-header"><div><strong>System observability</strong><small>Service activity from Datadog, separate from answer correctness</small></div><button className="switch" type="button" role="switch" aria-checked={showObservability} aria-label="Show system observability" aria-controls={showObservability ? "datadog" : undefined} onClick={() => setShowObservability(v => !v)}><span /></button></div>{showObservability && <div id="datadog" className="obs-body">{embedUrl ? <><iframe title="RTDP live Datadog dashboard" src={embedUrl} loading="lazy" sandbox="allow-scripts allow-same-origin allow-popups" referrerPolicy="strict-origin-when-cross-origin"/>{embedDelayed && <p>If the dashboard has not appeared, it may be blocked, expired, or unsupported by this browser.</p>}</> : <p>The live dashboard is not configured. No telemetry data is being substituted.</p>}{publicUrl && <a href={publicUrl} target="_blank" rel="noreferrer">Open the public dashboard</a>}<p>HTTP failures do not measure answer correctness.</p></div>}</section>
  </section>
  <section className="fleet" aria-labelledby="fleet-title">
   <div className="panel-head"><h2 id="fleet-title">Aircraft</h2><span className="count data">{data.aircraft.length}</span></div>
   {data.aircraft.length > 0 && <ul className="fleet-list">{data.aircraft.map(a => { const o = a.observation, on = o.icao24 === current; return <li key={o.icao24}><button type="button" aria-label={`${name(o)}, ${track(o.true_track)}`} aria-pressed={on} className={on ? "on" : ""} onClick={() => select(o.icao24)}><span className="fl-name">{name(o)}</span><span className="data">{track(o.true_track)}</span></button></li>; })}</ul>}
   {aircraft ? <div className="detail">
    <div className="detail-id"><strong>{name(aircraft.observation)}</strong><span className="data">{aircraft.observation.icao24}</span></div>
    <dl>
     <div className="wide"><dt>Position</dt><dd className="data">{deg(aircraft.observation.latitude)}°, {deg(aircraft.observation.longitude)}°</dd></div>
     <div><dt>Track</dt><dd className="data">{track(aircraft.observation.true_track)}</dd></div>
     <div><dt>Position time</dt><dd className="data">{utc(aircraft.observation.time_position)} UTC</dd></div>
     <div><dt>Last contact</dt><dd className="data">{utc(aircraft.observation.last_contact)} UTC</dd></div>
     <div><dt>Samples in window</dt><dd className="data">{frame?.observations.filter(o => o.icao24 === current).length ?? 0}</dd></div>
     <div><dt>Freshness</dt><dd>{aircraft.freshness}</dd></div>
     <div className="wide"><dt>Source</dt><dd className="data">{aircraft.observation.source_name}</dd></div>
    </dl>
   </div> : <p className="empty">{mapError || (!frame ? "Waiting for observation data…" : "No valid positions in this window.")}</p>}
   {exploring && <label className="aircraft-select">Select aircraft<select value={current ?? ""} onChange={e => select(e.target.value)}>{data.aircraft.map(a => <option value={a.observation.icao24} key={a.observation.icao24}>{name(a.observation)}</option>)}</select></label>}
   {frame?.partial && <p className="notice">Partial read: sampled historical observations, not current fleet state.</p>}
   {data.markerLimited && <p className="notice">Only 200 aircraft markers are displayed.</p>}
   {mapError && frame && <p className="notice">Refresh failed. Previously fetched observations remain displayed: {mapError}</p>}
   <p className="fine-print">Trail segments connect observed samples. They do not establish a complete flown route.</p>
  </section>
  <section className="chart" id="chart" aria-label="Chart">
   <div className="map-region" ref={mapRegion}><FlightMap aircraft={data.aircraft} selected={current} exploring={exploring} onSelect={select} onFailure={failTiles}/></div>
   <div className="chart-strip">
    <span className="strip-mode">{frame?.mode === "opensky" ? "OpenSky observations" : "Synthetic observations"}</span>
    {frame && <span className="data">{utcIso(frame.window.start)}–{utcIso(frame.window.end)} UTC</span>}
    {frame && <span className="strip-snap">Snapshot <span className="data">{frame.snapshot_id ?? "unavailable"}</span></span>}
   </div>
   <div className="map-heading" hidden={!exploring}><h2 ref={mapTitle} tabIndex={-1}>Explore observations</h2><p>Drag to pan. Select a marker or choose an aircraft.</p></div>
   {tileError && <p className="notice">Map tiles are unavailable. The chart grid, aircraft and agent remain usable.</p>}
   <div className="map-legend" aria-hidden="true"><span className="legend-dot"/>{frame?.mode === "opensky" ? "Observed position" : "Synthetic position"}<span className="legend-line"/>Selected trail</div>
  </section>
  <section className="feed" id="feed" aria-labelledby="feed-title">
   <div className="panel-head"><h2 id="feed-title">Latest observations</h2>{frame && <span className="count data">{feed.length} of {frame.observations.length}</span>}</div>
   {feed.length ? <ol className="feed-list">{feed.map((o, i) => <li key={`${o.icao24}-${o.last_contact}-${i}`} className={o.icao24 === current ? "on" : ""}><span className="data">{utc(o.last_contact)}</span><span className="fl-name">{name(o)}</span><span className="data">{deg(o.latitude, 2)}, {deg(o.longitude, 2)}</span><span className="data">{track(o.true_track)}</span></li>)}</ol>
    : <p className="empty">{frame ? "No observations in this window." : "Waiting for observation data…"}</p>}
  </section>
 </main>
</div>;
}
