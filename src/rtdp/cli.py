"""Command-line entry point.

``rtdp info``     prints the resolved configuration.
``rtdp ingest``   runs one ingestion batch into the bronze Iceberg table.
``rtdp demo``     Iceberg capability demos (Phase 3).
``rtdp serve``    starts the read-only FastAPI serving layer (Stage 2A).
``rtdp stream``   scheduled micro-batch ingestion (Stage 2B; near-real-time, not true streaming).
``rtdp maintain`` table maintenance, e.g. snapshot expiration (Stage 2B; metadata-only).
``rtdp agent``    natural-language agent over the read API (Stage D; read-only, HITL).
``rtdp mcp``      read-only MCP server over the read API (stdio; optional ``[mcp]`` extra).
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys

from .config import Settings


def _info(settings: Settings) -> int:
    print("Resolved RTDP configuration")
    print(f"  storage_backend    : {settings.storage_backend.value}")
    print(f"  warehouse_location : {settings.warehouse_location}")
    print(f"  catalog_name       : {settings.catalog_name}")
    print(f"  catalog_uri        : {settings.catalog_uri}")
    print(f"  table_identifier   : {settings.table_identifier}")
    print(f"  source             : {settings.source.value}")
    if settings.storage_backend.value != "file":
        endpoint = (
            settings.s3_endpoint_url
            if settings.storage_backend.value == "localstack"
            else "(real AWS)"
        )
        print(f"  s3_endpoint        : {endpoint}")
        print(f"  s3_bucket          : {settings.s3_bucket}")
        print(f"  aws_region         : {settings.aws_region}")
    return 0


def _ingest(settings: Settings, args: argparse.Namespace) -> int:
    from .dq import format_report
    from .ingest import run_ingest
    from .sources.synthetic import SyntheticSource

    source_kind = args.source or settings.source.value
    if source_kind == "opensky-live":
        from .sources.opensky import OpenSkyLiveSource

        source = OpenSkyLiveSource(settings)
    else:
        source = SyntheticSource(
            n_rows=args.rows, seed=args.seed, inject_failures=args.inject_failures
        )

    result = run_ingest(settings, source)
    print(format_report(result.dq))
    print()
    if not result.dq.ok:
        print(
            f"INGEST ABORTED: {result.dq.n_failures} FAIL-level violation(s); "
            f"nothing written to {result.table_identifier}.",
            file=sys.stderr,
        )
        return 1
    print(f"Wrote {result.rows_written} rows to {result.table_identifier}")
    print(f"  snapshot_id    : {result.snapshot_id}")
    print(f"  snapshot_count : {result.snapshot_count}")
    return 0


def _demo(settings: Settings, args: argparse.Namespace) -> int:
    from . import demos

    runners = {
        "catalog": (demos.demo_catalog, demos.format_catalog),
        "schema-evolution": (demos.demo_schema_evolution, demos.format_schema_evolution),
        "partition-evolution": (demos.demo_partition_evolution, demos.format_partition_evolution),
        "time-travel": (demos.demo_time_travel, demos.format_time_travel),
    }
    if args.name == "reset":
        print(f"Demo table reset (purged): {demos.reset_demo(settings)}")
        return 0
    if args.name == "all":
        for run, fmt in runners.values():
            print(fmt(run(settings)))
            print()
        return 0
    run, fmt = runners[args.name]
    print(fmt(run(settings)))
    return 0


def _serve(settings: Settings) -> int:
    import uvicorn

    from .api import create_app

    app = create_app(settings)
    print(
        f"Serving rtdp read-only API on http://{settings.api_host}:{settings.api_port}  "
        f"(OpenAPI docs at /docs). Read path only — no ingestion."
    )
    uvicorn.run(app, host=settings.api_host, port=settings.api_port)
    return 0


def _stream(settings: Settings, args: argparse.Namespace) -> int:
    from .sources.synthetic import ContinuousSyntheticSource
    from .stream import run_stream

    source_kind = args.source or settings.source.value
    if source_kind == "opensky-live":
        from .sources.opensky import OpenSkyLiveSource

        source = OpenSkyLiveSource(settings)
    else:
        source = ContinuousSyntheticSource(fleet_size=args.rows, seed=args.seed)

    interval = args.interval if args.interval is not None else settings.stream_interval_seconds
    max_batches = args.max_batches if args.max_batches is not None else settings.stream_max_batches

    print(
        f"Streaming micro-batches from {source.name} every {interval}s "
        f"(max_batches={max_batches or 'unbounded'}). Near-real-time micro-batch ingestion — "
        f"NOT true streaming. Ctrl+C to stop."
    )

    def _on_batch(i: int, result) -> None:
        dq = "PASS" if result.dq.ok else "FAIL"
        print(
            f"  batch {i}: wrote {result.rows_written} rows -> snapshot {result.snapshot_id} "
            f"(snapshot_count={result.snapshot_count}); DQ {dq}"
        )

    def _on_skip(i: int) -> None:
        print(f"  batch {i}: empty batch — skipped (no snapshot)")

    def _on_error(i: int, exc: Exception) -> None:
        print(f"  batch {i}: error: {exc} — backing off, will retry", file=sys.stderr)

    results = run_stream(
        settings,
        source,
        interval_seconds=interval,
        max_batches=max_batches,
        on_batch=_on_batch,
        on_skip=_on_skip,
        on_error=_on_error,
    )
    print(f"Stream stopped after {len(results)} appended micro-batch(es).")
    return 0


def _maintain(settings: Settings, args: argparse.Namespace) -> int:
    from . import query
    from .maintenance import expire_snapshots

    if args.action == "expire-snapshots":
        retain = args.retain if args.retain is not None else settings.expire_retain_last
        table = query.load_bronze_table(settings)
        expired = expire_snapshots(table, retain_last=retain)
        print(
            f"Expired {len(expired)} snapshot(s); retained the newest {retain}. "
            f"Metadata-only maintenance — data files are NOT deleted (not compaction)."
        )
        return 0

    print(f"Unknown maintenance action: {args.action}", file=sys.stderr)
    return 1


# Top-level modules of the optional [agent] extra; an ImportError naming anything else is a bug.
_AGENT_SDK_MODULES = {
    "langchain",
    "langchain_core",
    "langchain_openai",
    "langgraph",
    "langsmith",
    "openai",
}


def _agent(settings: Settings, args: argparse.Namespace) -> int:
    if args.memory and args.question and not args.interactive:
        print(
            "--memory works only in interactive mode: omit the question or pass --interactive.",
            file=sys.stderr,
        )
        return 2
    try:
        from .agent.runtime import answer_question, build_http_client, build_llm_client

        # runtime imports the model client lazily; load it now so a partial install gets the hint.
        importlib.import_module("rtdp.agent.llm")
        from langgraph.checkpoint.memory import InMemorySaver
    except ImportError as exc:
        # Only a missing [agent] SDK means "install the extra"; any other ImportError is a real
        # failure (e.g. a bug inside rtdp.agent) and must surface, not be masked.
        if (exc.name or "").partition(".")[0] not in _AGENT_SDK_MODULES:
            raise
        print(
            "The agent requires the optional [agent] extra.\n"
            "Install it with: uv sync --extra agent   (or: pip install 'rtdp[agent]')",
            file=sys.stderr,
        )
        return 2

    overrides: dict = {}
    if args.api_url is not None:
        overrides["agent_api_url"] = args.api_url
    if args.max_turns is not None:
        overrides["agent_max_turns"] = args.max_turns
    if overrides:
        settings = settings.model_copy(update=overrides)

    base_url = settings.agent_api_base_url
    client = build_http_client(settings)
    try:
        try:
            client.get(f"{base_url}/health")
        except Exception as exc:  # noqa: BLE001 — any transport failure means the API is down
            print(
                f"Read API not reachable at {base_url}: {exc}\nStart it first with `rtdp serve`.",
                file=sys.stderr,
            )
            return 2
        try:
            llm = build_llm_client(settings)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 2

        interactive = args.interactive or not args.question
        saver = InMemorySaver() if interactive and args.memory else None
        thread_no = 1

        def _ask(question: str) -> None:
            nonlocal thread_no
            result = answer_question(
                settings,
                question,
                llm=llm,
                client=client,
                checkpointer=saver,
                thread_id=f"cli-{thread_no}" if saver else None,
            )
            if args.json:
                import json

                print(
                    json.dumps(
                        {
                            "answer": result.answer,
                            "provenance": [vars(p) for p in result.provenance],
                            "complete": result.complete,
                            "tokens": result.tokens,
                        },
                        default=str,
                    )
                )
            else:
                print(result.answer)
                print(result.citation_line())
            if saver and (result.error or "").startswith("model refused"):
                thread_no += 1
                print("(memory reset: the model declined, so earlier turns are dropped)")

        if interactive:
            print("rtdp agent — interactive mode. Ask a question, or type 'quit' to exit.")
            if saver:
                print(
                    "Memory on: follow-up questions share this session. "
                    "It lives in this process only and is lost on exit."
                )
            while True:
                try:
                    question = input("agent> ").strip()
                except EOFError:
                    break
                if question.lower() in ("quit", "exit"):
                    break
                if question:
                    _ask(question)
        else:
            _ask(args.question)
        return 0
    finally:
        client.close()


def _mcp(settings: Settings, args: argparse.Namespace) -> int:
    if args.api_url is not None:
        settings = settings.model_copy(update={"agent_api_url": args.api_url})
    try:
        from .mcp.server import serve as mcp_serve
    except ImportError as exc:
        # Only a missing `mcp` SDK means "install the extra"; any other ImportError is a real
        # failure (e.g. a bug inside rtdp.mcp.server) and must surface, not be masked.
        if (exc.name or "").partition(".")[0] != "mcp":
            raise
        print(
            "The MCP server requires the optional [mcp] extra.\n"
            "Install it with: uv sync --extra mcp   (or: pip install 'rtdp[mcp]')",
            file=sys.stderr,
        )
        return 2
    return mcp_serve(settings)


_RAG_MODULES = {
    "langchain_pinecone",
    "langchain_text_splitters",
    "langchain_classic",
    "langchain_core",
    "opensearchpy",
    "pinecone",
}


def _docs_index_remote(settings: Settings, args: argparse.Namespace) -> int:
    from pathlib import Path

    try:
        from .agent.docs import default_root
        from .rag import build as rb
        from .rag.sources import load_manifest
        from .rag.store import StoreError, make_stores
    except ImportError as exc:
        # Only a missing [rag] dependency means "install the extra"; anything else must surface.
        if (exc.name or "").partition(".")[0] not in _RAG_MODULES:
            raise
        print(
            "docs-index build/promote/rollback/status require the optional [rag] extra.\n"
            "Install it with: uv sync --extra rag   (or: pip install 'rtdp[rag]')",
            file=sys.stderr,
        )
        return 2
    cmd = args.docs_command
    try:
        stores = make_stores(settings, build=cmd == "build")
        if cmd == "build":
            r = rb.build(
                stores,
                Path(args.build_dir or settings.docs_build_dir),
                load_manifest(),
                default_root() or Path("."),
            )
            if not r.built:
                print(f"version {r.version} already built ({r.chunks} chunks)")
                return 0
            print(
                f"version {r.version}: chunks={r.chunks} embedded={r.embedded} cached={r.cached} "
                f"embedding tokens (estimate, chars/4)={r.tokens_estimate}"
            )
        elif cmd == "promote":
            print(f"promoted {rb.promote(stores, Path(args.eval), args.version)}")
        elif cmd == "rollback":
            print(f"rolled back to {rb.rollback(stores)}")
        else:
            print(json.dumps(rb.status(stores), indent=2))
    except rb.RetentionFailed as e:
        print(str(e), file=sys.stderr)
        return 3
    except (StoreError, rb.PromotionRefused) as e:
        print(f"{cmd} failed: {e}", file=sys.stderr)
        return 1
    return 0


def _docs_index(settings: Settings, args: argparse.Namespace) -> int:
    from pathlib import Path

    if args.docs_command != "fetch":
        return _docs_index_remote(settings, args)

    from .agent.docs import default_root
    from .rag.parse import iter_corpus
    from .rag.sources import FetchError, fetch_aim, fetch_repo, load_manifest

    known = {"project", "aim", "stack"}
    only = set(args.only.split(",")) if args.only else set(known)
    if only - known:
        print(f"unknown --only value(s): {', '.join(sorted(only - known))}", file=sys.stderr)
        return 2
    build = Path(args.build_dir or settings.docs_build_dir)
    try:
        manifest = load_manifest()
        if "stack" in only:
            for entry in manifest["stack"]:
                fetch_repo(entry, build)
        if "aim" in only:
            if not manifest["aim"]["pages"]:
                print("aim: no pages pinned in sources.json; skipped", file=sys.stderr)
            fetch_aim(manifest["aim"], build)
    except FetchError as e:
        print(f"fetch failed: {e}", file=sys.stderr)
        return 1
    root = default_root()
    if root is None:
        only.discard("project")
    counts: dict[str, tuple[set[str], int]] = {}
    for source, path, _url, _lic, _sec in iter_corpus(build, manifest, root or Path("."), only):
        files, n = counts.get(source, (set(), 0))
        files.add(path)
        counts[source] = (files, n + 1)
    for source, (files, n) in sorted(counts.items()):
        print(f"{source}: {len(files)} files, {n} sections")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rtdp", description="Stage 1 Iceberg lakehouse CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("info", help="Print the resolved configuration")

    ingest = sub.add_parser("ingest", help="Ingest a batch into the bronze table")
    ingest.add_argument("--source", choices=["synthetic", "opensky-live"], default=None)
    ingest.add_argument("--rows", type=int, default=50, help="synthetic rows (default 50)")
    ingest.add_argument("--seed", type=int, default=42, help="synthetic seed (default 42)")
    ingest.add_argument(
        "--inject-failures",
        action="store_true",
        help="add FAIL-triggering rows (synthetic) to demo DQ abort",
    )

    demo = sub.add_parser("demo", help="Run an Iceberg capability demo (uses the demo.* table)")
    demo.add_argument(
        "name",
        choices=[
            "catalog",
            "schema-evolution",
            "partition-evolution",
            "time-travel",
            "all",
            "reset",
        ],
    )

    sub.add_parser("serve", help="Start the read-only FastAPI serving layer (Stage 2A)")

    stream = sub.add_parser(
        "stream",
        help="Scheduled micro-batch ingestion (Stage 2B; near-real-time, not true streaming)",
    )
    stream.add_argument("--source", choices=["synthetic", "opensky-live"], default=None)
    stream.add_argument(
        "--interval", type=int, default=None, help="seconds between polls (default from settings)"
    )
    stream.add_argument(
        "--max-batches", type=int, default=None, help="number of batches; 0 = until interrupted"
    )
    stream.add_argument(
        "--rows", type=int, default=8, help="synthetic fleet size per batch (default 8)"
    )
    stream.add_argument("--seed", type=int, default=42, help="synthetic seed (default 42)")

    maintain = sub.add_parser(
        "maintain", help="Table maintenance (Stage 2B; snapshot expiration is metadata-only)"
    )
    maintain.add_argument("action", choices=["expire-snapshots"])
    maintain.add_argument(
        "--retain", type=int, default=None, help="snapshots to keep (default from settings)"
    )

    agent = sub.add_parser(
        "agent",
        help=(
            "Natural-language agent over the read API (Stage D; read-only, HITL; "
            "requires the optional [agent] extra)"
        ),
    )
    agent.add_argument(
        "question", nargs="?", default=None, help="question to ask (omit for interactive mode)"
    )
    agent.add_argument("--interactive", "-i", action="store_true", help="interactive REPL mode")
    agent.add_argument(
        "--api-url", default=None, help="read API base URL (default: settings / local serve)"
    )
    agent.add_argument("--max-turns", type=int, default=None, help="tool-call budget per question")
    agent.add_argument(
        "--memory",
        action="store_true",
        help=(
            "interactive mode only: remember earlier questions and answers in this session "
            "(in-process only; lost on exit, not persisted)"
        ),
    )
    agent.add_argument(
        "--json", action="store_true", help="emit JSON (answer + provenance) instead of text"
    )

    mcp = sub.add_parser(
        "mcp",
        help="Read-only MCP server over the read API (stdio; requires the optional [mcp] extra)",
    )
    mcp.add_argument(
        "--api-url", default=None, help="read API base URL (default: settings / local serve)"
    )

    docs = sub.add_parser("docs-index", help="Docs corpus for the agent's docs search (Stage F)")
    docs_sub = docs.add_subparsers(dest="docs_command", required=True)
    fetch = docs_sub.add_parser("fetch", help="Fetch the pinned docs corpus and print counts")
    fetch.add_argument("--build-dir", default=None, help="fetch target (default: settings)")
    fetch.add_argument("--only", default=None, help="comma list of project,aim,stack")
    bld = docs_sub.add_parser("build", help="Chunk, embed and write a new index version")
    bld.add_argument("--build-dir", default=None, help="fetched corpus dir (default: settings)")
    prom = docs_sub.add_parser(
        "promote",
        help="Point the active version at a built one (exit 3: promoted, cleanup failed)",
    )
    prom.add_argument("--version", default=None, help="default: the version the eval scored")
    prom.add_argument("--eval", required=True, help="retrieval eval JSON for the guard")
    docs_sub.add_parser("rollback", help="Switch back to the previous version")
    docs_sub.add_parser("status", help="Show active/previous versions and record counts")

    args = parser.parse_args(argv)
    settings = Settings()

    if args.command == "info":
        return _info(settings)
    if args.command == "ingest":
        return _ingest(settings, args)
    if args.command == "demo":
        return _demo(settings, args)
    if args.command == "serve":
        return _serve(settings)
    if args.command == "stream":
        return _stream(settings, args)
    if args.command == "maintain":
        return _maintain(settings, args)
    if args.command == "agent":
        return _agent(settings, args)
    if args.command == "mcp":
        return _mcp(settings, args)
    if args.command == "docs-index":
        return _docs_index(settings, args)

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
