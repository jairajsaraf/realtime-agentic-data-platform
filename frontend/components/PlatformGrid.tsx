import { IconDatabase, IconApi, IconRobot, IconMapPin, IconShieldCheck } from "@tabler/icons-react";
import { BentoGrid, BentoGridItem } from "@/components/ui/bento-grid";
import { platformFacts } from "../lib/site-content";

// Cards follow the console's day/night tokens (globals.css) instead of the bento defaults.
const card = "border-[color:var(--rule)] bg-[var(--panel)] dark:border-[color:var(--rule)] dark:bg-[var(--panel)]";
// Full class names, not built from parts, so Tailwind's scanner generates them.
const text = (t: string, tone = "text-[color:var(--ink)]") => <span className={tone}>{t}</span>;
const icon = (i: React.ReactNode) => <span className="text-[color:var(--teal)]">{i}</span>;

const icons = [<IconDatabase size={18} />, <IconApi size={18} />, <IconRobot size={18} />, <IconMapPin size={18} />, <IconShieldCheck size={18} />];
// Spans fill two full rows of three on desktop: 2+1, then 1+1+1.
const spans = ["md:col-span-2", "", "", "", ""];

export default function PlatformGrid() {
  return (
    <section aria-labelledby="platform-heading" style={{ padding: "48px 36px", background: "var(--ground)", borderTop: "1px solid var(--rule)" }}>
      <h2 id="platform-heading" style={{ font: "600 24px/1.2 var(--font-ui),\"Segoe UI\",Arial,sans-serif", margin: "0 auto 24px", maxWidth: "80rem" }}>What the Platform Is Built From</h2>
      <BentoGrid className="md:auto-rows-auto">
        {platformFacts.map((x, i) => (
          <BentoGridItem key={x.title} className={`${card} ${spans[i]}`} icon={icon(icons[i])} title={text(x.title)} description={text(x.text, "text-[color:var(--dim)]")} />
        ))}
      </BentoGrid>
    </section>
  );
}
