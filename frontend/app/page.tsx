import type { Metadata } from "next";
import Workspace from "../components/Workspace";
// A page in the layout's own segment does not get the title template, so the suffix is written out.
export const metadata: Metadata = { title: "Live Map · RTDP Aviation Workspace" };
export default function Page() { return <Workspace/>; }
