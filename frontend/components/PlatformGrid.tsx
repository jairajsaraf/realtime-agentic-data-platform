import { IconDatabase, IconApi, IconRobot, IconMapPin, IconShieldCheck } from "@tabler/icons-react";
import { BentoGrid, BentoGridItem } from "@/components/ui/bento-grid";

// Cards follow the console's day/night tokens (globals.css) instead of the bento defaults.
const card = "border-[color:var(--rule)] bg-[var(--panel)] dark:border-[color:var(--rule)] dark:bg-[var(--panel)]";
// Full class names, not built from parts, so Tailwind's scanner generates them.
const text = (t: string, tone = "text-[color:var(--ink)]") => <span className={tone}>{t}</span>;
const icon = (i: React.ReactNode) => <span className="text-[color:var(--teal)]">{i}</span>;

// Spans fill two full rows of three on desktop: 2+1, then 1+1+1.
const items = [
  { t: "Iceberg lakehouse", d: "Catalog-backed bronze table with schema evolution, snapshots, time travel and ingestion-time data-quality checks.", i: <IconDatabase size={18} />, c: "md:col-span-2" },
  { t: "Read-only API", d: "Typed reads, bounding-box queries and interval aggregations over the bronze table.", i: <IconApi size={18} /> },
  { t: "Evidence-first agent", d: "Answers flight questions by calling the read API as its tools, and proposes fixes without making them.", i: <IconRobot size={18} /> },
  { t: "Aircraft data", d: "Live OpenSky state vectors polled into the lakehouse on a timer, or a five-aircraft synthetic fixture when live mode is off.", i: <IconMapPin size={18} /> },
  { t: "Data-quality gates", d: "Failing checks abort an ingest before anything is written. Warnings are reported and the run continues.", i: <IconShieldCheck size={18} /> },
];

export default function PlatformGrid() {
  return (
    <section aria-labelledby="platform-heading" style={{ padding: "48px 36px", background: "var(--ground)", borderTop: "1px solid var(--rule)" }}>
      <h2 id="platform-heading" style={{ font: "600 24px/1.2 var(--font-ui),\"Segoe UI\",Arial,sans-serif", margin: "0 auto 24px", maxWidth: "80rem" }}>What the platform is built from</h2>
      <BentoGrid className="md:auto-rows-auto">
        {items.map((x) => (
          <BentoGridItem key={x.t} className={`${card} ${x.c ?? ""}`} icon={icon(x.i)} title={text(x.t)} description={text(x.d, "text-[color:var(--dim)]")} />
        ))}
      </BentoGrid>
    </section>
  );
}
