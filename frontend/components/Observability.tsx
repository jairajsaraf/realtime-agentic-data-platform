"use client";
import { useEffect, useState } from "react";
export default function Observability({ embedUrl, publicUrl }: {
    embedUrl: string | null;
    publicUrl: string | null;
}) {
    const [showObservability, setShowObservability] = useState(false), [embedDelayed, setEmbedDelayed] = useState(false);
    useEffect(() => { if (!showObservability) {
        setEmbedDelayed(false);
        return;
    } const timer = setTimeout(() => setEmbedDelayed(true), 10000); return () => clearTimeout(timer); }, [showObservability]);
    return <section className="observability"><div className="obs-header"><div><strong>System observability</strong><small>Service activity from Datadog, separate from answer correctness</small></div><button className="switch" type="button" role="switch" aria-checked={showObservability} aria-label="Show system observability" aria-controls={showObservability ? "datadog" : undefined} onClick={() => setShowObservability(v => !v)}><span /></button></div>{showObservability && <div id="datadog" className="obs-body">{embedUrl ? <><iframe title="RTDP live Datadog dashboard" src={embedUrl} loading="lazy" sandbox="allow-scripts allow-same-origin allow-popups" referrerPolicy="strict-origin-when-cross-origin"/>{embedDelayed && <p>If the dashboard has not appeared, it may be blocked, expired, or unsupported by this browser.</p>}</> : <p>The live dashboard is not configured. No telemetry data is being substituted.</p>}{publicUrl && <a href={publicUrl} target="_blank" rel="noreferrer">Open the public dashboard</a>}<p>HTTP failures do not measure answer correctness.</p></div>}</section>;
}
