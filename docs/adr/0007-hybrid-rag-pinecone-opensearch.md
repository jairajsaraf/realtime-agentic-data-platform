# 7. Hybrid docs retrieval with Pinecone and Amazon OpenSearch

Status: Accepted. Amends ADR 0006 (the docs search part).

Date: 2026-12-06

## Context

ADR 0006 gave the agent `search_docs`, a keyword search (SQLite FTS5) over the tracked markdown.
Keyword search misses questions that use different words from the docs, and it could only search
this project's own files. The agent also needed to answer questions about the FAA Aeronautical
Information Manual (AIM) and the libraries the stack is built on, and the retrieval needed numbers
that say whether a change helps.

## Decision

- **Corpus.** The tracked docs (the same allowlist as ADR 0006), the FAA AIM, and the docs of Apache
  Iceberg, PyIceberg, DuckDB, FastAPI and LangChain at pinned commits, listed in
  `src/rtdp/rag/sources.json` with each licence. The AIM's reuse basis is 17 U.S.C. 105; that the
  AIM is a US Government work is inferred, not stated by the FAA. The corpus was trimmed to fit
  Pinecone Starter's monthly embedding budget; the manifest's exclude lists record what was left
  out and why. Fetched text, vectors and the build directory are never committed.
- **Dense leg.** Pinecone Starter (serverless) with Pinecone Inference embeddings,
  `llama-text-embed-v2` at 1024 dimensions.
- **Keyword leg.** One Amazon OpenSearch Service domain for BM25 (`english` analyzer): a single
  `t3.small.search` node, one AZ, no standby. Access is fine-grained access control with internal
  users over HTTPS basic auth: `rtdp_build` writes the index, `rtdp_read` only searches. There are
  no IAM users, roles or request signing. This is the project's one AWS resource.
- **Fusion and rerank.** LangChain retrievers: each leg returns its top 50, `EnsembleRetriever`
  fuses them with reciprocal rank fusion (c=60, equal weights, deduplicated by chunk id), and
  `ContextualCompressionRetriever` reranks with Pinecone's hosted `bge-reranker-v2-m3`.
  `pinecone-rerank-v0` was not used because it is deprecated. Windows of one section then collapse
  into one result.
- **Four modes, reported in every result as `retrieval`.** `hybrid_rerank` is the normal path.
  `hybrid` means both legs ran but the rerank was skipped (quota, error or timeout). `dense_rerank`
  means OpenSearch is not configured or failed; the label stays the same when the rerank was also
  skipped, and only the `rtdp.agent.retrieval` span's `rerank_skipped` attribute records that.
  `lexical` means the dense leg could not run (no `[rag]` extra, no Pinecone key, a Pinecone error
  or timeout, or no active index version): `search_docs` then runs the ADR 0006 FTS5 search over
  the tracked docs only. One search is capped at 25 s from its start (`SEARCH_DEADLINE_S`); the
  agent's HTTP calls have a separate per-call timeout (`agent_timeout_seconds`, default 60 s, 30 s
  in the demo). Credentials never reach errors, logs or span attributes.
- **Versioned indexes.** A version is a hash of the embedding model id and the sorted chunk ids.
  Each build writes Pinecone namespace `v<version>` and OpenSearch index `<prefix>-v<version>`
  (prefix `rtdp-docs` by default). Pinecone has no alias, so one record in a `_meta` namespace
  holds the active version, the previous one and the list of built versions. An embedding cache
  keyed by chunk hash and model means a rebuild of unchanged text embeds nothing.
- **Lifecycle.** `rtdp docs-index build` writes a new version and does not activate it. The
  retrieval eval scores that candidate, which must be listed in `_meta`. `promote` refuses unless
  the guard passes and the eval JSON's `index_version` equals the version being promoted. The
  guard: the upper end of hybrid+rerank recall@5's 95% interval must reach the better of the FTS5
  and BM25 point estimates. After a promote, retention keeps the last two built versions plus the
  active and previous ones. `rollback` swaps active and previous without a guard. The ANN benchmark
  runs after promote, on the active version, and gates nothing.
- **Eval.** `scripts/retrieval_eval.py` scores FTS5, BM25, dense, hybrid and hybrid+rerank on a
  frozen question set with recall@1, recall@5 and MRR and bootstrap 95% intervals. The metrics are
  section-level: each method's ranked list is deduplicated to one hit per section, matching the
  agent's window collapse. The FTS5 baseline here runs over the whole chunked corpus, so it is not
  the same search as the agent's lexical fallback. Results go to `results/retrieval_eval.json`;
  LangSmith receives the dataset and experiments, and no published number comes from LangSmith.
- **Tracing.** When `RTDP_LANGSMITH_API_KEY` is set, full agent runs are traced to LangSmith,
  including visitor questions on the demo and the tool results, which carry live OpenSky-derived
  data on the VM backend. Without the key, tracing is forced off. The `rtdp.agent.retrieval` span
  goes through the existing no-op OpenTelemetry boundary and never carries the query text.
- **Orchestration.** GitHub Actions runs the manual `rag-index` workflow (fetch, build, eval,
  promote, benchmark) in the `production` environment on `main` only. An Airflow DAG with the same
  steps except the benchmark runs locally through Compose and is tested in CI; Airflow is never a
  package dependency and does not run on the VM.
- **CI.** Pinecone Local is end-of-life, so CI covers Pinecone with fakes. The `rag-services` job
  runs a real OpenSearch container with the security plugin off. CI never calls Pinecone, AWS or
  LangSmith.

## Consequences

- `search_docs` now calls two external services directly. It still writes nothing; only the build
  side writes to the two indexes. The `rtdp.rag` package has its own AST boundary test (no query
  layer, catalog, pyiceberg, DuckDB, boto3, ingest or maintenance imports).
- Without keys, or with no promoted version, the agent behaves as under ADR 0006, and AIM or stack
  questions get an empty result with a note saying only the project docs are searchable.
- The tool is still registered only when the tracked docs ship with the install, even when the
  hybrid keys are set.
- Cost and lifetime. The OpenSearch domain runs on an AWS Free-plan account and draws down its
  credits. AWS's Free-plan terms say the account closes when the credits or the plan end; check
  the current terms. A domain cannot be stopped,
  only deleted. OpenSearch pricing and whether free-tier hours apply must be checked on AWS's
  pricing page; this record does not state them. Deleting the domain moves search to
  `dense_rerank`, but the build side (`rtdp docs-index build`, `promote`, `rollback`, `status` and the
  `rag-index` workflow) then fails, because it needs `RTDP_DOCS_OPENSEARCH_URL`.
- Pinecone Starter allows 500 reranks a month (60 a minute), shared by the demo and every eval run.
  When it is spent, results come back as `hybrid`. Whether Starter archives an inactive index, and
  how an archived index is restored, is not documented as of writing.
- The demo's questions and tool results leave the backend for LangSmith whenever its key is set.
  This was accepted with the tracing decision.
- Verified live once (2026-12-08): a `rag-index` run built index version `7d8349e151c5` through the
  domain's fine-grained access control, scored it, uploaded the eval to LangSmith and promoted it
  (`results/retrieval_eval.json`, `results/retrieval_bench.json`). On 2026-12-10 a live check on the
  VM backend returned reranked hybrid results and its agent run appeared as a LangSmith trace. CI
  covers these paths with fakes and a local container only.
