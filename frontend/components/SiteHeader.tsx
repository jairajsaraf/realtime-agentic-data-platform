"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import ThemeToggle from "./ThemeToggle";

const pages = [["/", "Live Map"], ["/observability", "Observability"], ["/how-its-built", "How It's Built"]] as const;
const SOURCE = "https://github.com/jairajsaraf/realtime-agentic-data-platform";

function Links() {
  const path = usePathname();
  return <>
    <nav aria-label="Main">{pages.map(([href, label]) => <Link key={href} href={href} aria-current={path === href ? "page" : undefined}>{label}</Link>)}</nav>
    <ThemeToggle/>
    <a className="source-link" href={SOURCE} target="_blank" rel="noreferrer">Source on GitHub</a>
  </>;
}

// The links render twice: inline from 861 px up, inside a Menu disclosure below. CSS hides the inactive copy.
export default function SiteHeader() {
  const pathname = usePathname(), home = pathname === "/";
  return <>
    <a className="skip-link" href={home ? "#aircraft-list" : "#content"} onClick={e => { if (home && !document.getElementById("aircraft-list")) { e.preventDefault(); document.getElementById("content")?.focus(); } }}>{home ? "Skip to aircraft list" : "Skip to content"}</a>
    <header className="topbar">
      <Link className="brand" href="/"><span className="brand-mark" aria-hidden="true"><svg viewBox="0 0 24 24" width="18" height="18"><path d="M12 2.5 14.6 9 21.5 12.5v2L14 12.6V18l2.4 2v1.5L12 20.3l-4.4 1.2V20l2.4-2v-5.4L2.5 14.5v-2L9.4 9z" fill="currentColor"/></svg></span><span><strong>RTDP</strong><span className="brand-name"> / Aviation Workspace</span></span></Link>
      <div className="topbar-actions wide"><Links/></div>
      <details className="topbar-menu" key={pathname}><summary>Menu</summary><div className="menu-body"><Links/></div></details>
    </header>
  </>;
}
