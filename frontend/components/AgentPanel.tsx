"use client";
import { useEffect, useRef, useState } from "react";
import { reply, validProposal, type Answer, type Proposal, type Status } from "../lib/api";
import { sseParser } from "../lib/sse";
import Observability from "./Observability";
const suggestions = ["How many distinct aircraft are represented in the data?", "What observations are available for DEMO03?", "Are there data-quality issues? Propose fixes without applying them."];
const SESSION_KEY = "rtdp-demo-session";
const store = (id?: string | null) => { try { if (id) sessionStorage.setItem(SESSION_KEY, id); else if (id === null) sessionStorage.removeItem(SESSION_KEY); return sessionStorage.getItem(SESSION_KEY); } catch { return null; } };
export default function AgentPanel({ embedUrl, publicUrl, exploring, onApproved }: {
    embedUrl: string | null;
    publicUrl: string | null;
    exploring: boolean;
    onApproved: () => void;
}) {
    const [question, setQuestion] = useState(suggestions[0]), [status, setStatus] = useState<Status | null>(null), [connection, setConnection] = useState("Connecting to the demo backend…"), [answer, setAnswer] = useState<Answer | null>(null), [running, setRunning] = useState(false), [error, setError] = useState(""), [statusRetry, setStatusRetry] = useState(0), [asked, setAsked] = useState(""), [draft, setDraft] = useState({ turn: -1, text: "" }), [live, setLive] = useState<{ kind: string; data: unknown }[]>([]), [hasSession, setHasSession] = useState(false), [proposal, setProposal] = useState<Proposal | null>(null), [deciding, setDeciding] = useState(false);
    const workspace = useRef<HTMLElement>(null), deciderBusy = useRef(false);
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
    useEffect(() => { if (workspace.current)
        workspace.current.inert = exploring; }, [exploring]);
    useEffect(() => setHasSession(!!store()), []);
    function newConversation() { store(null); setHasSession(false); setAsked(""); setAnswer(null); setProposal(null); setError(""); }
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
        const body = await reply<Answer>(response); setAnswer(body); setProposal(validProposal(body.proposal)); if (decision === "approve") onApproved();
    }
    catch (e) { setError(e instanceof Error ? e.message : "Request failed. It has not been retried."); }
    finally { deciderBusy.current = false; setDeciding(false); } }
    return <section className="dock" id="agent" ref={workspace} hidden={exploring} aria-labelledby="agent-title">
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
   <Observability embedUrl={embedUrl} publicUrl={publicUrl}/>
  </section>;
}
