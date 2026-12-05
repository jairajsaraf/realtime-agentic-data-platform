import type { Metadata } from "next";
import BuildSteps from "../../components/BuildSteps";
import PlatformGrid from "../../components/PlatformGrid";
export const metadata: Metadata = { title: "How It's Built" };
export default function Page() { return <main id="content"><h1>How It's Built</h1><BuildSteps/><PlatformGrid/></main>; }
