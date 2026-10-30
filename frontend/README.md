# Aviation workspace frontend

Next.js/TypeScript interface for the read-only agent and bounded aircraft observation API.

Run `npm ci`, then `npm run dev`. Configure the server-only values in `.env.example`
through environment settings; never commit real values. The backend origin must be
HTTPS (HTTP is allowed only for loopback development). The shared service token must
match the Hugging Face demo's Settings value.

Vercel's project root is this directory. Deployment and real secrets require separate
approval. The public default is synthetic data; map interaction never starts ingestion.

Optional `RTDP_DATADOG_EMBED_URL` and `RTDP_DATADOG_PUBLIC_URL` must be reviewed HTTPS
Datadog URLs. The public link is separate from a referrer-restricted embed. The dashboard
is mounted only after the visitor turns it on; dashboard failure does not disable the agent.

Verification: `npm run typecheck`, `npm run build`, `npx playwright install chromium`,
then `npm test`. Browser tests intercept backend traffic and map tiles; no live model,
OpenSky or Datadog service is used.

The map uses OpenStreetMap tiles with visible attribution and ordinary browser caching.
Do not prefetch, bulk-download or offer offline map downloads. Tile service availability
is independent of the read API. See https://operations.osmfoundation.org/policies/tiles/.

Framework references: https://nextjs.org/docs/app/getting-started/installation,
https://nextjs.org/docs/app/api-reference/file-conventions/route,
and https://leafletjs.com/reference.html.
