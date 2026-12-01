# 5. Live demo: a Vercel frontend and a single-VM backend with live OpenSky data

Status: Accepted. Supersedes the demo part of ADR 0004; micro-batch ingestion stands.

Date: 2026-12-01

## Context

ADR 0004 made the public demo a Hugging Face Space with synthetic data and no agent. The demo then
grew a Next.js frontend (`frontend/`) with a map and an agent panel, and the Space app grew an
authenticated demo transport (`/demo/status`, `/demo/map`, `/demo/ask`) and an opt-in live mode
that runs the `opensky-live` source in a background thread.

Live mode did not work on the Space: OpenSky blocks requests from the Space's cloud addresses.

## Decision

- Serve the demo UI from `frontend/` on Vercel. Its server routes forward only to one fixed
  backend origin, with a server-only service token. A Vercel WAF rule limits `/api/ask` to 10
  requests per 60 s per IP.
- Run the same `deploy/hf-space/app.py` on one Oracle Cloud VM as a systemd service behind Caddy
  (`deploy/vps/`), in live mode: it polls OpenSky `/states/all` for one bounding box every 60 s and
  appends each micro-batch to a temporary `file://` warehouse.
- Deploy the VM from CI with a gated `deploy-vps` job. Its SSH key is limited to a forced command
  that takes only a commit SHA, checks out that commit, restarts the service, and waits for the
  status route to return 200.
- Keep the Space and its `deploy-space` job as a fallback backend that can run on synthetic data.
- Run the agent in the backend process on a model chosen by the `RTDP_AGENT_*` settings only. It
  reads through the read API's routes in-process and stays read-only.
- Export traces over OTLP HTTP to Datadog US5 and embed a shared dashboard in the page behind a
  toggle.

## Consequences

- The demo now shows ingestion over time and the agent, which the Space demo did not.
- The backend is one host. The warehouse is lost on every restart and deploy, and the demo covers
  one bounding box.
- The VM is a host to maintain: firewall rules, secrets in a root-only environment file, and DNS
  are set by hand, outside CI.
- The WAF rule and an in-process cap of 60 model runs per hour limit use, but they are not
  authentication.
- Real OpenSky data still never runs in CI and is never committed; CI and the README's measured
  results stay synthetic.
- Running the agent on live data with Claude Haiku 5.5 exposed refusals on wide row dumps and
  miscounts on raw rows. The agent gained `summarize_flights`, a `fields` projection, and
  refusal handling in response.
