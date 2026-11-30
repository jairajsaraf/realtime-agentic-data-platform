import Workspace from "../components/Workspace";
import PlatformGrid from "../components/PlatformGrid";
export const dynamic = "force-dynamic";
function dashboardUrl(value?: string) { try {
    const u = new URL(value ?? "");
    return u.protocol === "https:" && !u.username && !u.password && (u.hostname === "datadoghq.com" || u.hostname.endsWith(".datadoghq.com")) ? u.href : null;
}
catch {
    return null;
} }
export default function Page() { return <><Workspace embedUrl={dashboardUrl(process.env.RTDP_DATADOG_EMBED_URL)} publicUrl={dashboardUrl(process.env.RTDP_DATADOG_PUBLIC_URL)}/><PlatformGrid/></>; }
