import type { Metadata } from "next";
import { Red_Hat_Display, Red_Hat_Mono, Red_Hat_Text } from "next/font/google";
import "leaflet/dist/leaflet.css";
import "./globals.css";
import { themeScript } from "../lib/theme-script";
const display = Red_Hat_Display({ subsets: ["latin"], weight: ["600"], variable: "--font-display" });
const text = Red_Hat_Text({ subsets: ["latin"], weight: ["400", "500"], variable: "--font-ui" });
const mono = Red_Hat_Mono({ subsets: ["latin"], weight: ["400", "500"], variable: "--font-data" });
export const metadata: Metadata = { title: "RTDP / Aviation workspace", description: "Flight-data agent with inspectable API evidence; any action needs your approval." };
export default function Layout({ children }: {
    children: React.ReactNode;
}) { return <html lang="en" data-mode="light" suppressHydrationWarning className={`${display.variable} ${text.variable} ${mono.variable}`}><head><script dangerouslySetInnerHTML={{ __html: themeScript }}/></head><body>{children}</body></html>; }
