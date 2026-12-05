export const pipeline: { step: string; fact: string }[] = [
    { step: "Iceberg lakehouse", fact: "Catalog-backed bronze table" },
    { step: "Read API", fact: "Read-only FastAPI over the table" },
    { step: "Micro-batch ingestion", fact: "Near-real-time appends, not streaming" },
    { step: "Agent", fact: "Calls the read API as its tools, plus a docs search" },
    { step: "Operations", fact: "Docker image, OpenTelemetry spans" },
];
export const platformFacts: { title: string; text: string }[] = [
    { title: "Iceberg lakehouse", text: "Catalog-backed bronze table with schema evolution, snapshots, time travel and ingestion-time data-quality checks." },
    { title: "Read-only API", text: "Typed reads, bounding-box queries and interval aggregations over the bronze table." },
    { title: "Evidence-first agent", text: "Answers flight questions by calling the read API as its tools, and proposes fixes without making them." },
    { title: "Aircraft data", text: "Live OpenSky state vectors polled into the lakehouse on a timer, or a five-aircraft synthetic fixture when live mode is off." },
    { title: "Data-quality gates", text: "Failing checks abort an ingest before anything is written. Warnings are reported and the run continues." },
];
