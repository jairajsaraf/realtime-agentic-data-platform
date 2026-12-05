import type { Metadata } from "next";
import Observability from "../../components/Observability";
import { dashboardUrl } from "../../lib/dashboard";
export const metadata: Metadata = { title: "Observability" };
export const dynamic = "force-dynamic";
export default function Page() { return <main id="content" tabIndex={-1} className="obs-page"><h1>Observability</h1><Observability embedUrl={dashboardUrl(process.env.RTDP_DATADOG_EMBED_URL)} publicUrl={dashboardUrl(process.env.RTDP_DATADOG_PUBLIC_URL)}/></main>; }
