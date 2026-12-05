"use client";
import { useCallback, useEffect, useState } from "react";
import { reply, type Status } from "../lib/api";
import type { MapFrame } from "../lib/map-data";
import LatestObservations from "./LatestObservations";
type Info = Status & { source?: string; rows_ingested?: number };
const when = (iso: string) => { const d = new Date(iso); return Number.isNaN(d.getTime()) ? iso : `${d.toISOString().slice(0, 16).replace("T", " ")} UTC`; };
const modeName = (m: string) => m === "synthetic" ? "Synthetic data" : m.startsWith("opensky") ? "OpenSky observations" : m;
const sourceName = (s: string) => s === "opensky_live" ? "OpenSky (live)" : s;
const Row = ({ k, v }: { k: string; v: React.ReactNode }) => <div><dt>{k}</dt><dd className="data">{v}</dd></div>;
export default function Observability({ embedUrl, publicUrl }: {
    embedUrl: string | null;
    publicUrl: string | null;
}) {
    const [info, setInfo] = useState<Info | null>(null), [frame, setFrame] = useState<MapFrame | null>(null), [error, setError] = useState<string | null>(null), [loading, setLoading] = useState(true);
    const [showObservability, setShowObservability] = useState(false), [embedDelayed, setEmbedDelayed] = useState(false);
    const load = useCallback(async (stale: () => boolean = () => false) => {
        setLoading(true); setError(null);
        const [s, m] = await Promise.allSettled([
            fetch("/api/status", { cache: "no-store" }).then(r => reply<Info>(r)),
            fetch("/api/map", { cache: "no-store" }).then(r => reply<MapFrame>(r)),
        ]);
        if (stale()) return;
        setInfo(s.status === "fulfilled" ? s.value : null);
        setFrame(m.status === "fulfilled" ? m.value : null);
        const failed = [s, m].find(x => x.status === "rejected") as PromiseRejectedResult | undefined;
        setError(failed ? (failed.reason instanceof Error ? failed.reason.message : "The backend is unavailable.") : null);
        setLoading(false);
    }, []);
    useEffect(() => { let ignore = false; void load(() => ignore); return () => { ignore = true; }; }, [load]);
    useEffect(() => { if (!showObservability) {
        setEmbedDelayed(false);
        return;
    } const timer = setTimeout(() => setEmbedDelayed(true), 10000); return () => clearTimeout(timer); }, [showObservability]);
    return <div className="obs-grid">
      <div className="obs-bar"><p>How the system looks right now. It is read once when the page opens.</p><button type="button" className="obs-refresh" onClick={() => void load()} disabled={loading}>Refresh</button></div>
      {error && <p className="error" role="alert">{error}</p>}
      <section className="obs-card" aria-labelledby="obs-status"><h2 id="obs-status">Backend Status</h2>
        {info ? <dl><Row k="Status" v={info.status}/><Row k="Mode" v={modeName(info.mode)}/><Row k="AI model set up" v={info.model_configured ? "Yes" : "No"}/><Row k="Busy" v={info.busy ? "Yes" : "No"}/>{info.source && <Row k="Source" v={sourceName(info.source)}/>}{typeof info.rows_ingested === "number" && <Row k="Records stored" v={info.rows_ingested}/>}</dl> : <p className="empty">{loading ? "Loading…" : "Status is not available."}</p>}
      </section>
      <section className="obs-card" aria-labelledby="obs-window"><h2 id="obs-window">Data Window</h2>
        {frame ? <><dl><Row k="Mode" v={modeName(frame.mode)}/><Row k="Window start" v={when(frame.window.start)}/><Row k="Window end" v={when(frame.window.end)}/><Row k="Data version" v={frame.snapshot_id ?? "None"}/><Row k="Some data missing" v={frame.partial ? "Yes" : "No"}/><Row k="Observations" v={frame.observations.length}/><Row k="Aircraft" v={new Set(frame.observations.map(o => o.icao24)).size}/></dl><p className="obs-note">Each data update gets a new version number.</p></> : <p className="empty">{loading ? "Loading…" : "The data window is not available."}</p>}
      </section>
      <div className="obs-wide"><LatestObservations frame={frame}/></div>
      <section className="obs-wide observability" aria-labelledby="obs-sys"><div className="obs-header"><div><h2 id="obs-sys">System Observability</h2><small>Service activity from Datadog, separate from answer correctness. Nothing loads until you switch it on.</small></div><button className="switch" type="button" role="switch" aria-checked={showObservability} aria-label="Show system observability" aria-controls={showObservability ? "datadog" : undefined} onClick={() => setShowObservability(v => !v)}><span /></button></div>{showObservability && <div id="datadog" className="obs-body">{embedUrl ? <><iframe title="RTDP live Datadog dashboard" src={embedUrl} loading="lazy" sandbox="allow-scripts allow-same-origin allow-popups" referrerPolicy="strict-origin-when-cross-origin"/>{embedDelayed && <p>If the dashboard has not appeared, it may be blocked, expired, or unsupported by this browser.</p>}</> : <p>The live dashboard is not configured. No telemetry data is being substituted.</p>}{publicUrl && <a href={publicUrl} target="_blank" rel="noreferrer">Open the public dashboard</a>}<p>HTTP failures do not measure answer correctness.</p></div>}</section>
    </div>;
}
