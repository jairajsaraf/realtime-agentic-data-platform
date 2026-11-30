import { IconDatabase, IconApi, IconRobot, IconMapPin, IconShieldCheck } from "@tabler/icons-react";
import { BentoGrid, BentoGridItem } from "@/components/ui/bento-grid";

// The page uses a light theme only, so the card's dark: variants are pinned to the light look.
const card = "dark:border-neutral-200 dark:bg-white";
const text = (t: string) => <span className="dark:text-neutral-600">{t}</span>;
const icon = (i: React.ReactNode) => <span className="text-neutral-500">{i}</span>;
const header = "min-h-24 rounded-lg bg-gradient-to-br from-neutral-200 to-neutral-100";

const items = [
  { t: "Iceberg lakehouse", d: "Catalog-backed bronze table with schema evolution, snapshots, time travel and ingestion-time data-quality checks.", i: <IconDatabase size={18} />, c: "md:col-span-2" },
  { t: "Read-only API", d: "Typed reads, bounding-box queries and interval aggregations over the bronze table.", i: <IconApi size={18} /> },
  { t: "Evidence-first agent", d: "Answers flight questions by calling the read API as its tools, and proposes fixes without making them.", i: <IconRobot size={18} /> },
  { t: "Synthetic aircraft", d: "Five aircraft and 155 observations in the public demo. No live provider data.", i: <IconMapPin size={18} /> },
  { t: "Data-quality gates", d: "Failing checks abort an ingest before anything is written. Warnings are reported and the run continues.", i: <IconShieldCheck size={18} />, c: "md:col-span-2" },
];

export default function PlatformGrid() {
  return (
    <section aria-labelledby="platform-heading" style={{ padding: "48px 36px", background: "var(--paper)", borderTop: "1px solid var(--line)" }}>
      <h2 id="platform-heading" style={{ font: "normal 28px/1.2 Georgia,serif", margin: "0 auto 24px", maxWidth: "80rem" }}>What the platform is built from</h2>
      <BentoGrid>
        {items.map((x) => (
          <BentoGridItem key={x.t} className={`${card} ${x.c ?? ""}`} header={<div className={header} />} icon={icon(x.i)} title={text(x.t)} description={text(x.d)} />
        ))}
      </BentoGrid>
    </section>
  );
}
