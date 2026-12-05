import type { Metadata } from "next";
import { Red_Hat_Display, Red_Hat_Mono, Red_Hat_Text } from "next/font/google";
import "leaflet/dist/leaflet.css";
import "./globals.css";
import SiteHeader from "../components/SiteHeader";
import { themeScript } from "../lib/theme-script";
const display = Red_Hat_Display({ subsets: ["latin"], weight: ["600"], variable: "--font-display" });
const text = Red_Hat_Text({ subsets: ["latin"], weight: ["400", "500"], variable: "--font-ui" });
const mono = Red_Hat_Mono({ subsets: ["latin"], weight: ["400", "500"], variable: "--font-data" });
export const metadata: Metadata = { title: { default: "RTDP Aviation Workspace", template: "%s · RTDP Aviation Workspace" }, description: "A live flight map, an agent that answers questions about the flight data, and system health. Any action the agent proposes needs your approval." };
export default function Layout({ children }: {
    children: React.ReactNode;
}) { return <html lang="en" suppressHydrationWarning className={`${display.variable} ${text.variable} ${mono.variable}`}><head><script dangerouslySetInnerHTML={{ __html: themeScript }}/></head><body><SiteHeader/>{children}</body></html>; }
