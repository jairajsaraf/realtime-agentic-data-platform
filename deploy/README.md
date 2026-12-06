# Deploy assets — single-host topology

Local, additive deploy assets for running the existing `rtdp` surfaces from one Docker image on
a single host. **Nothing here provisions cloud resources or contains real secrets.**

> **Status: portable VM path; host retired.** The single-host topology described below ran on one
> DigitalOcean droplet that is no longer running, so nothing in this folder is currently deployed
> from it. The files stay as a portable VM path. The public demo is the Vercel frontend plus the
> VM backend in `vps/` (live OpenSky), deployed by the `deploy-vps` CI job. The Hugging Face Space
> in `hf-space/` (synthetic by default), deployed by `deploy-space`, is the fallback.

> **VPS backend.** `vps/` runs the Space's `app.py` in live OpenSky mode on one VM (venv + systemd,
> Caddy in front), deployed by the `deploy-vps` CI job. See RUNBOOK section M.

> **Docs search on the demo backends.** The VM and the Space install `rtdp[agent,otel,rag]` from
> `hf-space/requirements.txt` (the VM's `vps/host_update.sh` installs from the same file). The
> agent's `search_docs` uses hybrid retrieval when `RTDP_DOCS_PINECONE_API_KEY`,
> `RTDP_DOCS_OPENSEARCH_URL` and `RTDP_DOCS_OPENSEARCH_AUTH` (the `rtdp_read` user) are set and an
> index version has been promoted, and keyword search over the tracked docs otherwise. With
> `RTDP_LANGSMITH_API_KEY` set, agent runs, including visitor questions and tool results, are
> traced to LangSmith. Set these by name only, never committed; RUNBOOK section N.

- `Dockerfile` (repo root) — one image; entrypoint is the `rtdp` CLI.
- `docker-compose.yml` — `api` (read API, always on) + `stream` (micro-batch writer, **opt-in via the
  `ingestion` profile**), a one-shot `maintain` profile, an `s3` profile (MinIO object storage), an
  `edge` profile (Caddy reverse proxy + HTTPS), and an `observability` profile (Datadog Agent OTLP
  intake).
- `Caddyfile` — Caddy site config; reverse-proxies the public hostname to the `api` service.
- `bootstrap_host.sh` — idempotent host prep (Docker, deploy user, UFW). Run once on a new host.
- `host_deploy.sh` — the host-side deploy action (compose pull + up + `/livez` liveness check) the
  retired SSH deploy job invoked.
- `hf-space/` — the Hugging Face Space (`app.py`, `requirements.txt`, the Space's own `README.md`) and
  the `deploy.sh` that the `deploy-space` CI job runs to push it.
- `vps/` — the Oracle VM backend kit (venv + systemd + Caddy) that runs the Space's `app.py` in
  live OpenSky mode, deployed by the `deploy-vps` CI job.
- `.env.example` — placeholder environment; copy to a local, gitignored `.env` or inject via a
  secrets manager. Never commit a real `.env`.

## File:// backend (default — runnable with no secrets)

```
docker compose -f deploy/docker-compose.yml up -d --build                       # api only (no writer)
docker compose -f deploy/docker-compose.yml --profile ingestion up -d --build   # api + stream writer
```

The `stream` writer is **opt-in behind the `ingestion` profile**, so a bare `up -d` (and `make
compose-up`) starts only `api`. `api` and `stream` share one volume; the SQLite catalog and warehouse
live on it. The API is on `http://localhost:8000` (`/docs`, `/health`). Until data exists `/health`
returns 503 — bring up the `ingestion` profile, or seed once with
`docker compose -f deploy/docker-compose.yml run --rm api ingest --rows 50`, so the first batch creates
the table and `/health` returns 200. The Docker healthcheck and the deploy probe use **`/livez`**
(liveness — 200 whenever the API process serves, no data required), so a fresh host becomes healthy and
deploys **without** starting ingestion; **`/health`** stays the readiness check (503 until the table
loads) that Datadog's `http_check` polls.

## S3-compatible backend (self-hosted MinIO via the `aws` backend)

The `rtdp` `aws` backend honors `RTDP_S3_ENDPOINT_URL` when it is explicitly set, so it can target
MinIO without any LocalStack involvement (real AWS remains the default when no endpoint is set).

1. Provide config/secrets (see `.env.example`). Set `RTDP_STORAGE_BACKEND=aws`, point
   `RTDP_S3_ENDPOINT_URL` at the MinIO service, and set `RTDP_AWS_ACCESS_KEY_ID` /
   `RTDP_AWS_SECRET_ACCESS_KEY` equal to the MinIO root credentials.
2. Bring up the `s3` profile (MinIO + a one-shot `minio-init` that creates the bucket):

   ```
   docker compose -f deploy/docker-compose.yml --profile s3 up -d --build
   ```

The MinIO **console is bound to `127.0.0.1:9001` (private/local-only)**; the S3 API (`:9000`) is
internal to the compose network only. The catalog stays local SQLite on the shared volume in all
backends (single-writer; keep one `stream` replica and schedule `maintain` not to overlap it).

### MinIO object-data location (`RTDP_MINIO_DATA_PATH`)

`RTDP_MINIO_DATA_PATH` is a **Compose/deployment-only** variable — **not** an `rtdp` application
`Settings` field / `RTDP_*` app setting. It selects the source of MinIO's `/data` mount:

- **Unset or empty** → the Docker **named volume `minio-data`** (the local/CI default). The Compose
  expression `${RTDP_MINIO_DATA_PATH:-minio-data}` falls back to `minio-data` when the variable is
  unset **or** empty.
- **An absolute host path** (production) → a **bind mount** onto that path, e.g. a dedicated block
  volume. The host filesystem must already be **mounted persistently**, and the destination directory
  must **exist with permissions the MinIO container can write**, before deploy.

**Render and inspect the effective mount before deploying** — check the `minio` service's `volumes:`
in the rendered model for both modes:

```
# Default — expect  source: minio-data   type: volume
docker compose -f deploy/docker-compose.yml --profile s3 config

# Absolute path — expect  source: /mnt/minio-data/minio   type: bind
RTDP_MINIO_DATA_PATH=/mnt/minio-data/minio \
  docker compose -f deploy/docker-compose.yml --profile s3 config
```

`/mnt/minio-data/minio` is a **generic example**; use your host's real block-volume path only in the
host's secret store (Doppler), never in the repo. When you switch to a bind mount, the old
`minio-data` named volume is left in place as **rollback protection — do not delete it during a
migration** (reclaiming its space is a separate, later step). Object-store capacity is **not** a
substitute for retention, snapshot expiration, orphan-file cleanup, compaction, monitoring, or
backups — those remain **follow-up** work, out of scope here.

### Ingestion writer (opt-in via the `ingestion` profile)

The `stream` micro-batch writer is gated behind the **`ingestion`** Compose profile — a service with
no profile is always started, so `stream` (like `maintain`) now starts **only** when its profile is
active:

- A **bare** `docker compose up -d` (and `make compose-up`) starts only `api`. The host deploy runs
  `COMPOSE_PROFILES=s3,edge,observability`, which **does not include `ingestion`, so the deploy will
  not select `stream`** — it stays stopped until you add `ingestion`.
- **Caveat:** explicitly targeting the service (`docker compose … up -d stream`) or adding `ingestion`
  to `COMPOSE_PROFILES` **can still start it** — the profile prevents *accidental* startup, not
  deliberate startup.
- To run the writer locally or resume ingestion on the host, add the profile:
  `docker compose -f deploy/docker-compose.yml --profile ingestion up -d` (or set
  `COMPOSE_PROFILES=…,ingestion`).

## Edge / TLS (profile `edge`)

Caddy terminates TLS and reverse-proxies the public hostname to the `api` service:

```
RTDP_PUBLIC_HOSTNAME=demo.example.me docker compose -f deploy/docker-compose.yml --profile edge up -d
```

- **Local:** `RTDP_PUBLIC_HOSTNAME` defaults to `localhost`; Caddy uses its internal CA, so test with
  `curl -k https://localhost/health` (or hit the API directly on `http://localhost:8000/health`).
- **Public host:** set `RTDP_PUBLIC_HOSTNAME` to the real domain (DNS A-record → host, ports 80/443
  open) and Caddy provisions/renews a Let's Encrypt certificate automatically. The Namecheap bundled
  certificate is unused.
- On the public host, set `RTDP_API_BIND=127.0.0.1` so the API's port 8000 is **not** exposed to the
  internet (Docker publishes past UFW, so binding to localhost — not just a firewall rule — is what
  keeps it private). Caddy still reaches the API as `api:8000` on the compose network.

## Observability (profile `observability`)

The OpenTelemetry boundary (`src/rtdp/telemetry.py`) exports traces over **OTLP gRPC**. The
`observability` profile runs a **Datadog Agent** that receives them on `datadog-agent:4317` (internal
compose network only — the port is never published). To enable export on the host:

- run the **deployed image, which includes the optional `[otel]` extra** (CI's `publish-image` builds
  it with `--build-arg RTDP_INSTALL_EXTRAS=otel`);
- set `RTDP_OTEL_ENABLED=true` and `RTDP_OTEL_EXPORTER_OTLP_ENDPOINT=http://datadog-agent:4317`;
- supply `DD_API_KEY` (via Doppler) and `DD_SITE` for the Agent;
- set **`DD_HOSTNAME`** to the configured Datadog host label (the deploy uses `rtdp-demo`, which the
  dashboard and monitors scope to via `host:`). A containerized Agent can't reliably derive its host
  name on DigitalOcean (no cloud metadata, no mounted Docker socket), so it must be set or the Agent
  exits.

The Agent also runs an **`http_check`** (`observability/http_check.yaml`, mounted read-only) against
the API's internal `/health`, emitting the `http.can_connect` service check tagged
`instance:rtdp_health` — no new host or public surface.

The Agent **requires `DD_API_KEY` to start**, so the `observability` profile is for the deployed host,
not the default/local path. Telemetry stays **no-op** unless both `RTDP_OTEL_ENABLED=true` and the
`[otel]` extra are present. **`/health` and CI never depend on Datadog**, and there is **no `/metrics`
endpoint**.

Import and validate the dashboard/monitors (`observability/dashboard.json`, `observability/monitors.json`)
against Datadog **US5** per **`observability/README.md`** — reviewable JSON, run by you with your own
keys, never in CI.

## Secrets (Doppler or host env)

All runtime config flows through the existing `RTDP_*` settings. Two equivalent ways to supply it:

- **Doppler (preferred for a deployed host):** `doppler run -- docker compose -f deploy/docker-compose.yml --profile s3 up -d`
- **Host env / local `.env`:** `cp deploy/.env.example .env` (kept gitignored), fill in values, then run compose.

**Secret boundary:**

- **GitHub `production` environment secrets** hold `HF_TOKEN` (used by `deploy-space`) and
  `VPS_SSH_KEY` and `VPS_KNOWN_HOSTS` (used by `deploy-vps`); the variables are `HF_SPACE_ID`,
  `HF_USERNAME` and `VPS_HOST`. (The SSH deploy credentials of the retired host are no longer used.)
  For the manual `rag-index` workflow the same environment holds the secrets
  `RTDP_DOCS_PINECONE_API_KEY`, `RTDP_DOCS_OPENSEARCH_AUTH` (the `rtdp_build` user) and
  `RTDP_LANGSMITH_API_KEY`, and the variable `RTDP_DOCS_OPENSEARCH_URL`.
- **Doppler** (on the host) injects the **app/runtime `RTDP_*`** secrets (plus `DD_API_KEY` and the
  MinIO/AWS credentials) into the containers via `doppler run -- docker compose ...`.

No keys are stored in the repo. The push and PR jobs in `ci.yml` never receive app runtime
secrets; only the manual `rag-index` workflow receives the docs index secrets above, per step.

## Snapshot maintenance

```
docker compose -f deploy/docker-compose.yml run --rm maintain
```

One-shot, metadata-only snapshot expiration. On a host, schedule via cron/systemd-timer so it does
not overlap a `stream` commit.

> Note: the droplet, MinIO volume, Doppler/Datadog accounts, and DNS were provisioned and the demo ran
> on that host (E6.2–E6.3); the host is now **retired**. See the "Stage E6 — single-host go-live" and
> teardown sections of `RUNBOOK.md` for how it was set up. These repo files still **contain no real
> secrets**; runtime config was injected on the host (Doppler), and CI deploy credentials live in the
> GitHub `production` environment.

## CI/CD

GitHub Actions (`.github/workflows/ci.yml`) validates the image, publishes it on `main`, and deploys
both demo backends (the VM and the Space) on `main`. Image validation is kept separate from
publishing, and publishing separate from deployment.

- **`docker-smoke`** (every push + PR) — builds the image and runs `scripts/docker_smoke.sh`
  (file:// synthetic seed → `rtdp serve` → `/health` 200) plus a `docker compose config`
  validation. Permissions: `contents: read` only. **Never logs in to or pushes to GHCR; needs no
  secrets** — so pull-request validation requires no cloud credentials.
- **`telemetry-otel`** (every push + PR) — installs the optional `[otel]` extra and runs the
  telemetry suite with coverage so the OpenTelemetry-enabled branches are measured. Permissions:
  `contents: read`; reuses the existing `CODECOV_TOKEN`; the tests never export spans.
- **`publish-image`** (push to `main` only; needs lint/unit + telemetry-otel + LocalStack integration + smoke) —
  builds and pushes `ghcr.io/<owner>/<repo>:<sha>` and `:latest` using the built-in
  `GITHUB_TOKEN` (`packages: write`). No external/cloud secret.
- **`deploy-space`** (push to `main` only; needs `test`, `agent-extra`, `rag-extra`,
  `telemetry-otel`, `frontend`, `integration-localstack` and `docker-smoke`;
  `environment: production`) — pushes
  `deploy/hf-space/` to the Hugging Face Space with plain git, no third-party action.
  `deploy/hf-space/deploy.sh` stages the Space files, replaces the
  `__RTDP_COMMIT_SHA__` placeholder in `requirements.txt` with the commit being deployed, and does a
  normal fast-forward push (never forced). The token is sent as an HTTP basic-auth header through
  environment variables, so it never appears in a command line. It runs only after a human approves
  the `production` environment. It does not verify that the Space came up: the build runs on Hugging
  Face after the push, so check the Space's `/health` yourself before advertising a URL.
- **`deploy-vps`** (push to `main` only; same `needs` list; `environment: production`) — SSH to the
  Oracle VM, where a forced command runs `vps/host_update.sh` with the commit SHA. It does nothing
  until the `VPS_HOST` variable is set. See RUNBOOK section M.
- **`rag-extra`**, **`rag-services`** and **`airflow-dag`** (every push + PR; no secrets) test the
  docs retrieval code with fakes, a local OpenSearch container, and an Airflow install of its own.
- **`rag-index`** (`.github/workflows/rag-index.yml`; manual `workflow_dispatch` only, `main` only,
  `environment: production`) fetches, builds, evaluates, promotes and benchmarks the live docs
  indexes. It is gated like a deploy; see RUNBOOK section N.
- The earlier SSH `deploy` job, which targeted the retired VM host, was removed. `host_deploy.sh` and
  `bootstrap_host.sh` remain for the portable VM path below.

### Required GitHub settings (manual; not automated here)
- Create a **`production` Environment** with **required reviewers** and restrict deployment branches
  to `main`. The deploy job waits for a reviewer's approval before it runs.
- Add the `production` **environment secret** `HF_TOKEN`: a Hugging Face **fine-grained** token with
  write access to the one Space only (Hugging Face recommends fine-grained tokens for production).
- Add the `production` **environment variable** `HF_SPACE_ID` (`owner/name` of the Space). Optionally
  add `HF_USERNAME` (the account the token belongs to; defaults to the owner part of `HF_SPACE_ID`).
- GHCR packages are **private by default**; make the package public only if the image should be
  anonymously pullable.
- For `deploy-vps`, add the `production` secrets `VPS_SSH_KEY` and `VPS_KNOWN_HOSTS` and the
  variable `VPS_HOST`.
- For `rag-index`, add the `production` secrets `RTDP_DOCS_PINECONE_API_KEY`,
  `RTDP_DOCS_OPENSEARCH_AUTH` and `RTDP_LANGSMITH_API_KEY` and the variable
  `RTDP_DOCS_OPENSEARCH_URL` (RUNBOOK section N).
- No other repository secrets are required beyond the existing `CODECOV_TOKEN`. The old
  `DEPLOY_SSH_*` secrets are no longer used and can be deleted.

### Manual approval flow
The deploy jobs are wired but **gated**: on a push to `main` they queue against the `production`
environment and does nothing until a required reviewer approves it in the GitHub UI
(**Actions → the run → Review deployments → Approve**). Nothing deploys from a PR or a feature
branch, and CI provisions no infrastructure.

## Portable VM path (host retired)

The notes below cover the retired E6 host's compose deploy (`host_deploy.sh`), which CI no longer
runs. They apply only if you wire your own SSH deploy to a new host: `host_deploy.sh` and
`bootstrap_host.sh` still work for that, and `docker-smoke` still checks them. The VM backend
deploys through `deploy-vps` and `vps/host_update.sh` (RUNBOOK section M).

### Checkout alignment (host must match the approved commit)
`host_deploy.sh` deploys the compose file and mounted config (`docker-compose.yml`,
`observability/http_check.yaml`, `Caddyfile`) **from the host's git checkout** while the image is the
CI-approved SHA-pinned ref — it does **not** `git pull`. To stop an approved image running against a
stale checkout, the gated deploy passes `RTDP_DEPLOY_EXPECTED_SHA=$GITHUB_SHA` and the **CI deploy
wrapper** — the approved stdin script, enforced even if the host's own `host_deploy.sh` is stale —
**aborts before `compose pull/up` unless the host `HEAD` matches the approved commit AND the worktree is
clean** (`git status --porcelain` empty; gitignored files like a host `.env` don't count). `host_deploy.sh`
carries the same guard as defense-in-depth for manual/local runs. Verify-only — the deploy never modifies
the checkout (no-op when the var is unset).

**Advance the host checkout out-of-band before approving/running the gated deploy** — as the `deploy`
user on the host:

```
cd "$DEPLOY_SSH_PATH"            # e.g. /opt/rtdp
git fetch origin main
git checkout <approved-sha>      # or: git pull --ff-only  (if tracking main)
git status --short               # expect clean
```

## Teardown

(The host is already retired; this section is kept for anyone redeploying the VM path.)

Full teardown and cost control are documented in `RUNBOOK.md` ("Teardown & cost control"). Two things
to do **first**, before the host goes away: remove the **Live demo** callout from the repo `README.md`
and clear the live URL from the **GitHub About** description, so the docs never advertise an offline
demo. Then destroy the droplet — that, not `docker compose down`, is what stops billing — and revoke
the Doppler host token.
