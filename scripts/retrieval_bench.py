"""ANN benchmark (Stage F): Pinecone approximate search against exact cosine over the same vectors.

    uv run --extra rag python scripts/retrieval_bench.py [--questions PATH] [--build-dir DIR]

Exact search is numpy cosine over the build cache's stored vectors; ANN is `query(top_k=10)` in the
active namespace. Reports recall@10 of ANN against exact (mean with bootstrap 95% interval) and
p50/p95 latency of each search. Query embedding time is not part of either latency. Live: embeds
the questions and queries Pinecone only when you run it. Writes results/retrieval_bench.json.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

# numpy is not declared in pyproject (locked via pandas); declaring it needs approval.
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import retrieval_eval as ev  # noqa: E402

DEFAULT_OUT = ev.REPO_ROOT / "results" / "retrieval_bench.json"
K = 10


def _lat(ms: list[float]) -> dict:
    return {"p50": float(np.percentile(ms, 50)), "p95": float(np.percentile(ms, 95))}


def run_bench(ids: list[str], matrix, queries, ann, index_version: str | None = None) -> dict:
    """`ann(vector) -> list of chunk ids` (top 10). `matrix` rows align with `ids`."""
    m = np.asarray(matrix, dtype=np.float32)
    m = m / np.linalg.norm(m, axis=1, keepdims=True)
    recalls, t_ann, t_exact = [], [], []
    for q in queries:
        qv = np.asarray(q, dtype=np.float32)
        qv = qv / np.linalg.norm(qv)
        t = time.perf_counter()
        sims = m @ qv
        top = np.argsort(-sims)[:K]
        exact = [ids[i] for i in top]
        t_exact.append(ev._ms(t))
        t = time.perf_counter()
        got = list(ann(q))[:K]
        t_ann.append(ev._ms(t))
        recalls.append(len(set(got) & set(exact)) / len(exact))
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": ev._commit(),
        "index_version": index_version,
        "n_vectors": len(ids),
        "n_queries": len(recalls),
        "recall_at_10": ev.bootstrap_ci(recalls),
        "latency_ms": {"ann": _lat(t_ann), "exact": _lat(t_exact)},
    }


def main(argv: list[str] | None = None, *, settings=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--questions", type=Path, default=ev.DEFAULT_QUESTIONS)
    p.add_argument("--out", type=Path, default=DEFAULT_OUT)
    p.add_argument(
        "--build-dir", type=Path, default=None, help="docs build dir (default: settings)"
    )
    args = p.parse_args(argv)
    try:
        questions, _ = ev.load_questions(args.questions)
    except (OSError, ValueError) as exc:
        return ev._fail(f"questions file: {exc}")
    if settings is None:
        from rtdp.config import Settings

        settings = Settings()

    from rtdp.rag import search as rs
    from rtdp.rag.build import EmbedCache
    from rtdp.rag.chunk import chunk_sections
    from rtdp.rag.parse import iter_corpus
    from rtdp.rag.sources import load_manifest

    build_dir = Path(args.build_dir or settings.docs_build_dir)
    chunks = chunk_sections(iter_corpus(build_dir, load_manifest(), ev.REPO_ROOT))
    cache = EmbedCache(build_dir / "embed_cache.sqlite")
    try:
        vecs = {c.id: cache.get(c.id) for c in chunks}
    finally:
        cache.close()
    ids = [i for i, v in vecs.items() if v is not None]
    if not ids:
        return ev._fail(f"no cached vectors under {build_dir}; run `rtdp docs-index build`")
    from rtdp.rag.build import version_of

    ver = version_of(chunks)
    try:
        conn = rs._connect(settings)
        built = ev._built_versions(conn)
    except rs.RagUnavailable as exc:
        return ev._fail(f"Pinecone unavailable: {exc.reason}")
    if ver not in built or len(ids) != len(chunks):
        return ev._fail("cached vectors do not match a built index version; rebuild or fetch first")
    queries = [conn["embed"].embed_query(q["question"][:500]) for q in questions]

    def ann(vector):
        res = conn["index"].query(vector=vector, top_k=K, namespace=f"v{ver}")
        return [m["id"] if isinstance(m, dict) else m.id for m in res["matches"]]

    out = run_bench(ids, [vecs[i] for i in ids], queries, ann, ver)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
