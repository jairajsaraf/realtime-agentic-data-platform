# 6. Gated map refresh and docs search in the demo agent

Status: Accepted. Amends ADR 0002. Amended by [ADR 0007](0007-hybrid-rag-pinecone-opensearch.md):
`search_docs` now uses hybrid retrieval when configured, with this lexical search as its fallback.

Date: 2026-12-03

## Context

ADR 0002 made the agent an HTTP-only client of the read API with no write tool. The demo wanted
three things beyond that: conversations that span several questions, a way for the agent to act on
the map while a person stays in control, and answers to how-to questions from the project docs.

## Decision

- Add opt-in session memory to the demo backend. A client sends an `X-Demo-Session` header on
  `POST /demo/ask` or `POST /demo/ask/stream`. The server issues a random id and returns it in the
  same header. Each session owns its own LangGraph `InMemorySaver`, so one conversation cannot read
  another's history. Nothing is written to disk. A session expires after 30 minutes idle, a backend
  process keeps at most 50 sessions and evicts the least recently used, and a conversation allows
  10 questions before HTTP 409 `conversation_full`. The model sees at most the 4 earlier questions.
  Without the header every question is independent.
- Give runs that carry a session one extra tool, `refresh_map`. Calling it only proposes rebuilding
  the demo map from the latest table snapshot. LangChain's `HumanInTheLoopMiddleware` pauses the run
  and the response carries a `proposal`. `POST /demo/ask/decision` approves or rejects it. Approve
  rebuilds the map once through the read API. Reject runs nothing. A proposal expires after 300 s
  and can be decided once. While one is pending, the session refuses new questions.
- Add `search_docs`, the agent's RAG path: a read-only lexical search over a fixed allowlist of
  tracked markdown files. It uses an in-memory SQLite FTS5 index, opens no table or catalog, and
  writes no file or database. It is the one read that does not go through the read API.

## Consequences

- No tool writes table data. `refresh_map` changes only the demo map, and only after a person
  approves.
- The gated tool exists only in the demo and only for runs with a session. Adding another gated
  action needs a new review of this decision.
- Conversations and pending approvals live in process memory. A restart or deploy loses them,
  including a proposal awaiting a decision. This is by design.
- The system prompt says the data tools are read-only HTTP calls and states what `search_docs`
  and `refresh_map` do if they are provided, so it stays true when either tool is absent.
- The preregistered eval runs with docs search off and without the gated tool, so its results cover
  neither.
- Not verified: whether Server-Sent Events from `/demo/ask/stream` stream unbuffered through
  proxies, CDNs and the Gradio mount (tests cover it in-process only), and whether Claude Haiku 5.5
  proposes `refresh_map` in live use (tests use a scripted model).
- The agent's RAG is lexical (keyword) retrieval, not semantic or vector retrieval.
