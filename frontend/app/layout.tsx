import type { Metadata } from "next";
import { IBM_Plex_Mono, IBM_Plex_Sans_Condensed } from "next/font/google";
import "leaflet/dist/leaflet.css";
import "./globals.css";
const sans = IBM_Plex_Sans_Condensed({ subsets: ["latin"], weight: ["400", "500", "600"], variable: "--font-ui" });
const mono = IBM_Plex_Mono({ subsets: ["latin"], weight: ["400", "500"], variable: "--font-data" });
export const metadata: Metadata = { title: "RTDP / Aviation workspace", description: "Read-only flight-data agent with inspectable API evidence over live or synthetic aircraft observations." };
export default function Layout({ children }: {
    children: React.ReactNode;
}) { return <html lang="en" className={`${sans.variable} ${mono.variable}`}><body>{children}</body></html>; }
