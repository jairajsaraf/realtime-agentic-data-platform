---
title: rtdp read API demo
sdk: gradio
sdk_version: "6.30.0"
python_version: "3.12.12"
app_file: app.py
pinned: false
short_description: Read-only Iceberg lakehouse API demo, synthetic by default
---

# Aviation workspace backend

Synthetic data only by default. Startup creates five synthetic aircraft with 31
historical positions each, for 155 observations in two snapshots (75 and 80 rows).
Both agent and map read the same API-backed warehouse. The fixed window is
2026-10-29 12:00:00–12:15:00 UTC; it never advances to imply live data. Live mode
is opt-in; see below.

The Gradio page retains the read-API inspection controls. A surrounding FastAPI
application exposes `GET /demo/status`, `GET /demo/map`, `POST /demo/ask`, and
`POST /demo/ask/decision` for the separate frontend. Every `/demo` route, including the stream
route below, requires `Authorization: Bearer <token>` matching
`RTDP_DEMO_SERVICE_TOKEN`; missing configuration disables access. Store the token
only in server environments, never in browser configuration.
`POST /demo/ask/stream` (same auth and limits) streams the run as Server-Sent Events:
tool calls, tool results and draft answer text as they happen, then one `done` with the
same body as `/demo/ask`, or `error`. `/demo/ask` stays as the fallback.
Sessions are opt-in. Send `X-Demo-Session` on `/demo/ask` or `/demo/ask/stream`; the server
returns a random id in the same header, and each session keeps its own in-process history
(30 minutes idle, 50 sessions, 10 questions, 4 earlier questions visible to the model).
Runs with a session get a `refresh_map` tool that only proposes rebuilding the map. The
response is incomplete with a `proposal`, and `POST /demo/ask/decision` with
`{"proposal_id": "...", "decision": "approve" | "reject"}` resumes it. Approve rebuilds the
map once; reject runs nothing. A proposal expires after 300 s and is decided once. Sessions and
pending proposals live in process memory, so a restart loses them. The demo backends (VM and
Space) get the `search_docs` tool because the tracked docs ship inside the installed package. It
uses hybrid retrieval (Pinecone and Amazon OpenSearch) when the docs search settings below are set
and an index version has been promoted, and keyword search over the tracked docs otherwise.
Not verified live: whether the stream passes unbuffered through proxies, CDNs and the Gradio
mount, and whether the live model proposes `refresh_map`.
Status checks read-API `/health`; an unavailable read API returns HTTP 503.
Model configuration is reported separately and does not determine data readiness.

The agent requires the existing `[agent]` extra and `RTDP_AGENT_BASE_URL`,
`RTDP_AGENT_MODEL`, and the provider key when needed. The deployment installs
`rtdp[agent,otel,rag]` at the approved commit SHA. Model calls happen on the server,
with four turns, eight tool calls, a thirty-second model-call timeout and a
100-row DQ cap. Questions are bounded to 2,000 characters; one run is admitted
at a time with a ten-second cooldown, at most 60 runs per hour per process and no queue.
There are no automatic model retries and no paid fallback. Configure an unbilled provider
project for free-only usage; cooldown is a capacity control, not a monetary guarantee.

The map resolves a snapshot before reading at most five API pages, caches the
shared frame for thirty seconds, and marks capped reads partial. Partial samples
do not establish current aircraft state. Snapshot IDs reach browsers as strings.
Remote page sizes may be clamped by that API: offsets advance by the number of
returned observations, and only an empty remote page establishes completeness.
The warehouse uses local `file://` storage, a dev/CI convenience rebuilt at startup,
not the target lakehouse storage architecture. Ingestion is near-real-time
micro-batch ingestion, not true streaming.

## Live mode (opt-in)

Synthetic is the default and needs no OpenSky access. Set `RTDP_DEMO_DATA_MODE=opensky`
to skip synthetic startup and run a daemon thread inside the Space that polls OpenSky
every `RTDP_STREAM_INTERVAL_SECONDS` (default 60) and appends to the same local `file://`
warehouse the in-process read API serves. No remote read API is involved. The warehouse is
ephemeral: data resets whenever the Space restarts or sleeps. Every 10 successful appends
the thread expires old Iceberg snapshots, keeping the newest `expire_retain_last` (default 10).
The page and `/demo/status` report which mode is running.

OpenSky blocks the Space's cloud addresses, so live mode is used by the VM backend
(`deploy/vps/`, RUNBOOK section M), which runs this `app.py`.

Live mode needs, by name only (never committed). On the VM they go in `/etc/rtdp/demo.env`
(RUNBOOK section M). Setting them as Space variables configures only the fallback Space,
which cannot reach OpenSky:

- `RTDP_DEMO_DATA_MODE=opensky`
- `RTDP_OPENSKY_CLIENT_ID`, `RTDP_OPENSKY_CLIENT_SECRET` (secrets)
- `RTDP_OPENSKY_STATES_URL`: the `/states/all` URL with a bounding-box query, to control credits
- `RTDP_STREAM_INTERVAL_SECONDS`
- `RTDP_DEMO_SERVICE_TOKEN` (secret, shared with the frontend)
- `RTDP_AGENT_BASE_URL`, `RTDP_AGENT_MODEL`, `RTDP_AGENT_API_KEY` (secret) for the agent
- Optional tracing: `RTDP_OTEL_ENABLED`, `RTDP_OTEL_EXPORTER_OTLP_ENDPOINT`,
  `RTDP_OTEL_EXPORTER_OTLP_PROTOCOL` (`http/protobuf`; Datadog's agentless OTLP intake
  does not accept gRPC) and `RTDP_OTEL_EXPORTER_OTLP_HEADERS` (secret, a JSON object)
- Optional docs search (RUNBOOK section N): `RTDP_DOCS_PINECONE_API_KEY` (secret),
  `RTDP_DOCS_OPENSEARCH_URL` (no credentials in it) and `RTDP_DOCS_OPENSEARCH_AUTH` (secret,
  `rtdp_read:<password>`). Without them `search_docs` answers from the tracked docs only.
- Optional `RTDP_LANGSMITH_API_KEY` (secret). When it is set, agent runs, including visitor
  questions and tool results, are traced to LangSmith.

OpenSky credits: each `/states/all` call costs 1 credit for a bounding box up to 25 sq deg,
2 up to 100, 3 up to 400, and 4 for anything larger or global
(<https://openskynetwork.github.io/opensky-api/rest.html>). Daily credits are
`86400 / interval x cost`. A 25 sq deg box at 60 s uses 1,440 credits a day, 36% of the
4,000/day standard-user allowance; scale the interval with the box (120 s for 2 credits,
180 s for 3). Check the account's tier first: a 400/day tier does not fit these.

The applicable OpenSky agreement or licence, public-display permission, and quota review must
be in place before live mode is enabled on a public backend. Credentials alone do not authorize
activation. No real flight records belong in this repository.

Telemetry is optional and cannot determine API readiness. Configure the existing
telemetry boundary and exporter using server secrets. The browser's dashboard
visibility toggle never enables/disables tracing. Publish only a separately
reviewed sanitized public dashboard.

The Space remains a Gradio SDK application. `app.py` mounts Gradio into FastAPI
and starts it through Gradio's `launch(app_kwargs=...)`, which ZeroGPU hardware requires. Its never-called `@spaces.GPU` function preserves
the existing ZeroGPU startup check; the workload itself needs no GPU. Deployment
keeps the existing three-file payload, replacing the requirements commit placeholder
with the exact approved revision. No deployment is performed by editing these files.
