import Workspace from "../components/Workspace";
import PlatformGrid from "../components/PlatformGrid";
import { dashboardUrl } from "../lib/dashboard";
export const dynamic = "force-dynamic";
export default function Page() { return <><Workspace embedUrl={dashboardUrl(process.env.RTDP_DATADOG_EMBED_URL)} publicUrl={dashboardUrl(process.env.RTDP_DATADOG_PUBLIC_URL)}/><PlatformGrid/></>; }
