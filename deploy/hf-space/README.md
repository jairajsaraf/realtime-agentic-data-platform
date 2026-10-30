---
title: rtdp read API demo
sdk: gradio
sdk_version: "6.30.0"
python_version: "3.12.12"
app_file: app.py
pinned: false
short_description: Read-only Iceberg lakehouse API demo, synthetic data only
---

# Aviation workspace backend

Synthetic data only by default. Startup creates five synthetic aircraft with 31
historical positions each, for 155 observations in two snapshots (75 and 80 rows).
Both agent and map read the same API-backed warehouse. The fixed window is
2026-10-29 12:00:00–12:15:00 UTC; it never advances to imply live data.

The Gradio page retains the read-API inspection controls. A surrounding FastAPI
application exposes `GET /demo/status`, `GET /demo/map`, and `POST /demo/ask` for
the separate frontend. All three require `Authorization: Bearer <token>` matching
`RTDP_DEMO_SERVICE_TOKEN`; missing configuration disables access. Store the token
only in server environments, never in browser configuration.
Status checks read-API `/health`; an unavailable read API returns HTTP 503.
Model configuration is reported separately and does not determine data readiness.

The agent requires the existing `[agent]` extra and `RTDP_AGENT_BASE_URL`,
`RTDP_AGENT_MODEL`, and the provider key when needed. The deployment installs
`rtdp[agent,otel]` at the approved commit SHA. Model calls happen on the server,
with four turns, eight tool calls, a thirty-second model-call timeout and a
100-row DQ cap. Questions are bounded to 2,000 characters; one run is admitted
at a time with a ten-second cooldown and no queue. There are no automatic model
retries and no paid fallback. Configure an unbilled provider project for free-only
usage; cooldown is a capacity control, not a monetary guarantee.

The map resolves a snapshot before reading at most five API pages, caches the
shared frame for thirty seconds, and marks capped reads partial. Partial samples
do not establish current aircraft state. Snapshot IDs reach browsers as strings.
Remote page sizes may be clamped by that API: offsets advance by the number of
returned observations, and only an empty remote page establishes completeness.
The warehouse uses local `file://` storage, a dev/CI convenience rebuilt at startup,
not the target lakehouse storage architecture. Ingestion is near-real-time
micro-batch ingestion, not true streaming.

`RTDP_DEMO_DATA_MODE=opensky` skips synthetic startup and requires an explicitly
configured `RTDP_AGENT_API_URL` pointing at the separately operated read API.
This flag does not fetch OpenSky or start ingestion. Real-mode deployment requires
the applicable written OpenSky agreement, public-display permission, quota review,
and separate activation approval. Credentials alone do not authorize activation.
No real flight records belong in this repository.

Telemetry is optional and cannot determine API readiness. Configure the existing
telemetry boundary and exporter using server secrets. The browser's dashboard
visibility toggle never enables/disables tracing. Publish only a separately
reviewed sanitized public dashboard.

The Space remains a Gradio SDK application. `app.py` mounts Gradio into FastAPI
and starts uvicorn on port 7860. Its never-called `@spaces.GPU` function preserves
the existing ZeroGPU startup check; the workload itself needs no GPU. Deployment
keeps the existing three-file payload, replacing the requirements commit placeholder
with the exact approved revision. No deployment is performed by editing these files.
