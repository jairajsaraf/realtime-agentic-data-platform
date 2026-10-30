import type { Metadata } from "next";
import "leaflet/dist/leaflet.css";
import "./globals.css";
export const metadata: Metadata = { title: "RTDP · Aviation workspace", description: "Read-only flight-data agent with inspectable API evidence and synthetic aircraft observations." };
export default function Layout({ children }: {
    children: React.ReactNode;
}) { return <html lang="en"><body>{children}</body></html>; }
