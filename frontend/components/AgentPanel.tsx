"use client";
import { useEffect, useRef, useState } from "react";
import { reply, validProposal, type Answer, type Proposal, type Status } from "../lib/api";
import { sseParser } from "../lib/sse";
const suggestions = ["How many distinct aircraft are represented in the data?", "What observations are available for DEMO03?", "Are there data-quality issues? Propose fixes without applying them."];
type Ev = { kind: string; data: any };
// One row per tool, in first-seen order. Calls are counted; a result only adds a tool never seen as a call (counted by its results). Nameless events are skipped.
const steps = (events: Ev[]): [string, number][] => { const m = new Map<string, number>(), name = (d: any) => typeof (d?.name ?? d?.tool_name) === "string" ? (d.name ?? d.tool_name) as string : "", called = new Set(events.filter(e => e.kind === "tool_call").map(e => name(e.data))); for (const e of events) { const n = name(e.data); if (n && (e.kind === "tool_call" || (e.kind === "tool_result" && !called.has(n)))) m.set(n, (m.get(n) ?? 0) + 1); } return [...m]; };
const Timeline = ({ rows, extra }: { rows: [string, number][]; extra?: React.ReactNode }) => rows.length || extra ? <ol className="timeline" aria-label="Steps taken">{rows.map(([n, c]) => <li key={n}><span className="step-name">{n}</span><span className="step-count">{c === 1 ? "1 lookup" : `${c} lookups`}</span></li>)}{extra}</ol> : null;
const SESSION_KEY = "rtdp-demo-session";
const store = (id?: string | null) => { try { if (id) sessionStorage.setItem(SESSION_KEY, id); else if (id === null) sessionStorage.removeItem(SESSION_KEY); return sessionStorage.getItem(SESSION_KEY); } catch { return null; } };
export default function AgentPanel({ exploring, onApproved }: {
    exploring: boolean;
    onApproved: () => void;
}) {
    const [question, setQuestion] = useState(suggestions[0]), [status, setStatus] = useState<Status | null>(null), [connection, setConnection] = useState("Connecting to the demo backend…"), [answer, setAnswer] = useState<Answer | null>(null), [running, setRunning] = useState(false), [error, setError] = useState(""), [statusRetry, setStatusRetry] = useState(0), [asked, setAsked] = useState(""), [draft, setDraft] = useState({ turn: -1, text: "" }), [live, setLive] = useState<{ kind: string; data: unknown }[]>([]), [hasSession, setHasSession] = useState(false), [proposal, setProposal] = useState<Proposal | null>(null), [deciding, setDeciding] = useState(false), [decided, setDecided] = useState<"approved" | "rejected" | null>(null);
    const workspace = useRef<HTMLElement>(null), field = useRef<HTMLTextAreaElement>(null), deciderBusy = useRef(false);
    useEffect(() => { let stopped = false, timer: ReturnType<typeof setTimeout>; const controller = new AbortController(); const deadline = Date.now() + 60000; async function check() { try {
        const s = await reply<Status>(await fetch("/api/status", { cache: "no-store", signal: controller.signal }));
        if (stopped)
            return;
        setStatus(s);
        setConnection(s.model_configured ? "Ready for a question" : "The agent is not set up on this demo; the map still works.");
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
    useEffect(() => { if (workspace.current)
        workspace.current.inert = exploring; }, [exploring]);
    useEffect(() => setHasSession(!!store()), []);
    function newConversation() { field.current?.focus(); store(null); setHasSession(false); setAsked(""); setAnswer(null); setProposal(null); setDecided(null); setError(""); }
    async function ask(e: React.FormEvent) { e.preventDefault(); if (running)
        return; setAsked(question); setRunning(true); setError(""); setAnswer(null); setProposal(null); setDecided(null); setDraft({ turn: -1, text: "" }); setLive([]); field.current?.focus(); let reader: ReadableStreamDefaultReader<Uint8Array> | undefined; try {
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
        void reader?.cancel().catch(() => {}); setDraft({ turn: -1, text: "" }); setLive([]); setRunning(false); const a = document.activeElement; if (!a || a === document.body || a.matches(".composer-footer .primary")) field.current?.focus();
    } }
    async function decide(decision: "approve" | "reject") { if (!proposal || deciderBusy.current) return; deciderBusy.current = true; setDeciding(true); setError(""); try {
        const response = await fetch("/api/ask/decision", { method: "POST", headers: { "Content-Type": "application/json", "X-Demo-Session": store() ?? "" }, body: JSON.stringify({ proposal_id: proposal.id, decision }), signal: AbortSignal.timeout(245000) });
        const sid = response.headers.get("x-demo-session"); if (sid) store(sid); setHasSession(!!store());
        if (!response.ok && ![429, 503].includes(response.status)) setProposal(null);
        const body = await reply<Answer>(response); setAnswer(body); setProposal(validProposal(body.proposal)); setDecided(decision === "approve" ? "approved" : "rejected"); if (decision === "approve") onApproved();
    }
    catch (e) { setError(e instanceof Error ? e.message : "Request failed. It has not been retried."); }
    finally { deciderBusy.current = false; setDeciding(false); field.current?.focus(); } }
    const liveRows = steps(live), keptRows = answer ? steps(answer.tool_events.map(e => ({ kind: e.event, data: e.data }))) : [];
    return <section className="dock" id="agent" ref={workspace} hidden={exploring} aria-labelledby="agent-title">
   <div className="agent-head"><div className="panel-head"><h2 id="agent-title">Agent</h2><span className="badge">Read-only</span></div>{hasSession && !running && <button type="button" className="button" onClick={newConversation}>New conversation</button>}</div>
   <div className="agent-thread region-scroll">
   {!asked && <p className="dock-intro">Ask a question about the flights on the map. The agent looks up the answer in the flight database and lists every lookup it made. It can suggest refreshing the map, but nothing runs unless you approve it.</p>}
   {asked && <p className="asked"><span className="speaker">You asked</span>{asked}</p>}
   {error && <p className="error" role="alert">{error}</p>}
   {running && <div aria-live="polite"><Timeline rows={liveRows} extra={draft.text ? <li className="draft"><span className="step-name">Drafting…</span><span className="meta">Draft only, not yet the answer.</span><span className="draft-copy" aria-hidden="true">{draft.text}</span></li> : null}/>{!liveRows.length && !draft.text && <p className="meta">Working on it…</p>}</div>}
   {answer && <section className="answer">
    <h3 className="speaker">{answer.complete ? "Agent Answer" : "Incomplete Answer"}</h3>
    <Timeline rows={keptRows}/>
    <p className="answer-copy">{answer.answer}</p>
    {answer.error && <p className="error">{answer.error}</p>}
    <div className="sources">{answer.provenance.length > 0 && <span className="sources-label">{answer.provenance.length === 1 ? "1 source" : `${answer.provenance.length} sources`}</span>}{answer.provenance.length ? <ul>{answer.provenance.map((p, i) => { const m = /^([A-Z]+)\s+(.*)$/.exec(p.endpoint); return <li key={i} className="chip">{m ? <><b>{m[1]}</b><code>{m[2]}</code></> : <code>{p.endpoint}</code>}{p.snapshot_id && <span className="snap">data version <code>{p.snapshot_id}</code></span>}</li>; })}</ul> : <span className="none">No sources were returned.</span>}</div>
    <p className="meta">{answer.turns} {answer.turns === 1 ? "model call" : "model calls"}</p>
    {/* Opening the log scrolls it into the thread's view, so the evidence is not left below the fold. */}
    <details className="evidence" onToggle={e => { if (e.currentTarget.open) e.currentTarget.scrollIntoView({ block: "nearest" }); }}><summary>Inspect executed tools and evidence</summary><div className="term" role="group" aria-label="Lookup log"><div className="term-bar">lookup log: {answer.tool_events.length} {answer.tool_events.length === 1 ? "entry" : "entries"}</div><div className="term-body">{answer.tool_events.map((event, i) => <div key={i} className="term-entry"><div className="term-line"><span className="term-prompt" aria-hidden="true">$</span> <strong>{event.event}</strong></div><pre>{JSON.stringify(event.data, null, 2)}</pre></div>)}</div></div><p className="fine-print">Data-quality checks only cover the sampled time window and row limit.</p></details>
   </section>}
   </div>
   {proposal && !running && <section className="proposal" aria-labelledby="proposal-title">
    <h3 className="speaker" id="proposal-title">Proposed Action</h3>
    <p className="answer-copy">{proposal.description}</p>
    <p className="fine-print">It runs only if you approve. Rejecting runs nothing.</p>
    <div className="composer-footer"><button type="button" className="button primary" disabled={deciding} onClick={() => void decide("approve")}>Approve</button><button type="button" className="button" disabled={deciding} onClick={() => void decide("reject")}>Reject</button></div>
    {deciding && <p className="fine-print" role="status">Sending your decision…</p>}
   </section>}
   {decided && !proposal && !running && <p className="decision" data-state={decided}>{decided === "approved" ? "You approved this action." : "You rejected this action. Nothing ran."}</p>}
   <form onSubmit={ask} className="composer">
    <label htmlFor="question">What would you like to know?</label>
    <textarea id="question" ref={field} maxLength={2000} required value={question} onChange={e => setQuestion(e.target.value)} aria-describedby="connection"/>
    <div className="suggestions">{suggestions.map((s, i) => <button key={s} onClick={() => setQuestion(s)} type="button" aria-pressed={question === s}>{["Count aircraft", "Inspect DEMO03", "Diagnose quality"][i]}</button>)}</div>
    <div className="composer-footer">
     <p id="connection" className={`connection ${status?.model_configured ? "ok" : "wait"}`} role="status">{running ? "The agent is working. Each lookup appears above as it happens." : proposal ? "Approve or reject the proposed action first." : answer ? (answer.complete ? "Answer ready." : "Answer ready, but incomplete.") : connection}</p>
     <button className="button primary" disabled={running || !!proposal || !status?.model_configured}>{running ? "Agent running…" : "Ask agent"}</button>
    </div>
    {hasSession && !running && <p className="fine-print">Follow-up questions remember this conversation in this tab.</p>}
    {!status?.model_configured && <button type="button" className="button retry" onClick={() => setStatusRetry(v => v + 1)}>Retry connection</button>}
   </form>
  </section>;
}
