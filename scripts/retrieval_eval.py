"""Retrieval eval for the docs index (Stage F): FTS5, BM25, dense, hybrid, hybrid+rerank.

    uv run --extra rag python scripts/retrieval_eval.py                # all methods, local only
    uv run --extra rag python scripts/retrieval_eval.py --upload       # also LangSmith experiments
    uv run --extra rag python scripts/retrieval_eval.py --methods fts5,bm25 --questions PATH

The frozen questions file is the source of truth. recall@1, recall@5 and MRR are computed here from
the retrieved chunk lists, with bootstrap 95% intervals; the numbers in results/retrieval_eval.json
(and so the README) never come from LangSmith. The JSON is written before any upload.
Live: Pinecone (query, rerank), OpenSearch and LangSmith are called only when you run this.

Quota: Pinecone rerank is capped at 500 requests/month and 60/min, and that quota is SHARED with
the live demo's traffic. A full run spends about one rerank call per question; run it when the
demo is quiet. Progress is checkpointed to `<out>.partial.jsonl` so a failed run resumes without
repeating paid calls; a rerank 429 is retried once after ~60 s, then the run aborts (it never
falls back to the fused order). The checkpoint is deleted after the final JSON is written.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import subprocess
import sys
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

# numpy is not declared in pyproject (it is locked via pandas); declaring it would change the
# dependency surface, which needs approval.
import numpy as np

try:  # the heading cap is half of the scoring key; the scoring tests run without the [rag] extra
    from rtdp.rag.chunk import MAX_HEADING_CHARS
except ImportError as exc:  # pinned to chunk.MAX_HEADING_CHARS by test_heading_cap_matches_chunk
    if not (exc.name or "").startswith("langchain"):
        raise
    MAX_HEADING_CHARS = 300

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_QUESTIONS = REPO_ROOT / "tests" / "fixtures" / "retrieval_eval" / "questions.json"
DEFAULT_OUT = REPO_ROOT / "results" / "retrieval_eval.json"
METHODS = ("fts5", "bm25", "dense", "hybrid", "hybrid_rerank")
TAGS = ("paraphrase", "identifier", "unanswerable")
SOURCES = ("project", "aim", "stack")
SEED, RESAMPLES, TOP = 20261206, 10_000, 10
# Same endpoint the agent pins (rtdp.agent.runtime): no env var can redirect the key.
LANGSMITH_API_URL = "https://api.smith.langchain.com"


# --------------------------------------------------------------------------- questions


def load_questions(path: Path) -> tuple[list[dict], str]:
    """(questions, sha256 of the raw file). ValueError when the file breaks the schema."""
    raw = Path(path).read_bytes()
    data = json.loads(raw)
    if data.get("version") != 1 or not isinstance(data.get("questions"), list):
        raise ValueError("questions file must be {'version': 1, 'questions': [...]}")
    seen = set()
    for q in data["questions"]:
        if not (isinstance(q.get("id"), str) and isinstance(q.get("question"), str)):
            raise ValueError(f"bad question entry: {q!r}")
        if q["id"] in seen or q.get("tag") not in TAGS or q.get("source") not in SOURCES:
            raise ValueError(f"bad id, tag or source for {q['id']!r}")
        seen.add(q["id"])
        gold = q.get("gold")
        if not isinstance(gold, list) or bool(gold) == (q["tag"] == "unanswerable"):
            raise ValueError(f"{q['id']}: gold must be empty exactly for unanswerable questions")
        for g in gold:
            if not all(isinstance(g.get(k), str) for k in ("source", "path", "heading_path")):
                raise ValueError(f"{q['id']}: bad gold entry {g!r}")
    return data["questions"], hashlib.sha256(raw).hexdigest()


# --------------------------------------------------------------------------- scoring


def _triple(d: dict) -> tuple[str, str, str]:
    heading = (d.get("heading_path") or "")[:MAX_HEADING_CHARS]
    return (d.get("source", ""), d.get("path", ""), heading)


def is_relevant(meta: dict, gold: list[dict]) -> bool:
    """True when the chunk, or any place it occurs (deduplicated chunks), is a gold section."""
    want = {_triple(g) for g in gold}
    occ = meta.get("occurrences") or []
    if isinstance(occ, str):
        occ = json.loads(occ)
    return any(_triple(d) in want for d in [meta, *occ])


def question_scores(relevant: list[bool]) -> dict:
    """recall@1, recall@5 and MRR (0 when nothing relevant is in the top 10) for one ranked list."""
    top = relevant[:TOP]
    first = next((i for i, r in enumerate(top) if r), None)
    return {
        "recall@1": float(any(top[:1])),
        "recall@5": float(any(top[:5])),
        "mrr": 0.0 if first is None else 1.0 / (first + 1),
    }


def bootstrap_ci(values, seed: int = SEED, resamples: int = RESAMPLES) -> dict:
    """Mean and percentile 95% interval over question resamples; fixed seed, so reproducible."""
    x = np.asarray(values, dtype=float)
    if x.size == 0:
        return {"point": None, "ci95": [None, None]}
    idx = np.random.default_rng(seed).integers(0, x.size, size=(resamples, x.size))
    lo, hi = np.percentile(x[idx].mean(axis=1), [2.5, 97.5])
    return {"point": float(x.mean()), "ci95": [float(lo), float(hi)]}


def _metrics(rows: list[dict], seed: int, resamples: int) -> dict:
    return {
        m: bootstrap_ci([r[m] for r in rows], seed, resamples)
        for m in ("recall@1", "recall@5", "mrr")
    }


def _total(timings: dict) -> float:
    """Wall time as production sees it: the dense and BM25 legs run in parallel (max, not sum)."""
    legs = [timings[k] for k in ("dense", "bm25") if k in timings]
    rest = sum(v for k, v in timings.items() if k not in ("dense", "bm25"))
    return rest + (max(legs) if len(legs) == 2 else sum(legs))


def _spread(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "min": None, "p50": None, "p95": None, "max": None}
    a = np.asarray(values, dtype=float)
    return {
        "n": int(a.size),
        "min": float(a.min()),
        "p50": float(np.percentile(a, 50)),
        "p95": float(np.percentile(a, 95)),
        "max": float(a.max()),
    }


def summarise(
    questions: list[dict], results: dict, seed: int = SEED, resamples: int = RESAMPLES
) -> dict:
    """One method's block of the output. `results[qid] = {"hits": [(meta, score)], "timings"}`."""
    rows, groups = [], {"by_source": defaultdict(list), "by_tag": defaultdict(list)}
    top1, stages = [], defaultdict(list)
    for q in questions:
        r = results[q["id"]]
        for stage, ms in {**r["timings"], "total": _total(r["timings"])}.items():
            stages[stage].append(ms)
        if q["tag"] == "unanswerable":
            if r["hits"]:
                top1.append(r["hits"][0][1])
            continue
        row = question_scores([is_relevant(m, q["gold"]) for m, _ in r["hits"]])
        rows.append(row)
        groups["by_source"][q["source"]].append(row)
        groups["by_tag"][q["tag"]].append(row)
    out = _metrics(rows, seed, resamples)
    for name, g in groups.items():
        out[name] = {k: {"n": len(v), **_metrics(v, seed, resamples)} for k, v in sorted(g.items())}
    out["unanswerable_top1_score"] = _spread(top1)
    out["latency_ms"] = {
        s: {"p50": float(np.percentile(v, 50)), "p95": float(np.percentile(v, 95))}
        for s, v in stages.items()
    }
    return out


def _commit() -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return out.stdout.strip()


def dedupe_sections(hits: list) -> list:
    """Section-level ranking, like production's window collapse: first rank per section wins."""
    seen, out = set(), []
    for m, score in hits:
        t = _triple(m)
        if t not in seen:
            seen.add(t)
            out.append((m, score))
    return out


def _is_quota(exc: Exception) -> bool:
    try:
        from rtdp.rag.search import RerankQuota
    except ImportError:
        return type(exc).__name__ == "RerankQuota"
    return isinstance(exc, RerankQuota)


def _load_checkpoint(path: Path, sha: str, index_version) -> dict:
    done = {}
    if path is None or not path.exists():
        return done
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue  # a torn last line from a killed run
        if r.get("questions_sha256") == sha and r.get("index_version") == index_version:
            done[(r["method"], r["qid"])] = {"hits": r["hits"], "timings": r["timings"]}
    return done


def run_eval(
    questions: list[dict],
    sha: str,
    runners: dict,
    index_version: str | None,
    seed: int = SEED,
    resamples: int = RESAMPLES,
    *,
    checkpoint: Path | None = None,
    retry_delay: float = 60.0,
    sleep=time.sleep,
    log=print,
) -> dict:
    """Run every runner over every question and build the results document (no LangSmith).

    With `checkpoint`, each finished (method, question) is appended to it and reused on restart."""
    done = _load_checkpoint(checkpoint, sha, index_version)
    if "hybrid_rerank" in runners:
        todo = sum(("hybrid_rerank", q["id"]) not in done for q in questions)
        log(f"Planned rerank calls: {todo} (shared monthly quota: 500)")
    raw, methods = {}, {}
    for name, run in runners.items():
        raw[name] = {}
        for q in questions:
            r = done.get((name, q["id"]))
            if r is None:
                try:
                    hits, timings = run(q["question"], None)
                except Exception as exc:
                    if not _is_quota(exc):
                        raise
                    log(f"Rerank quota hit; retrying once in {retry_delay:.0f}s")
                    sleep(retry_delay)
                    hits, timings = run(q["question"], None)  # a second 429 aborts the run
                r = {"hits": dedupe_sections(hits)[:TOP], "timings": timings}
                if checkpoint is not None:
                    row = {
                        "questions_sha256": sha, "index_version": index_version,
                        "method": name, "qid": q["id"], **r,
                    }  # fmt: skip
                    with checkpoint.open("a", encoding="utf-8") as f:
                        f.write(json.dumps(row) + "\n")
            raw[name][q["id"]] = r
        methods[name] = summarise(questions, raw[name], seed, resamples)
    doc = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": _commit(),
        "index_version": index_version,
        "questions_sha256": sha,
        "n_questions": len(questions),
        "n_answerable": sum(q["tag"] != "unanswerable" for q in questions),
        "seed": seed,
        "resamples": resamples,
        "methods": methods,
        "langsmith": {"dataset": None, "experiments": {m: None for m in methods}},
    }
    return {"doc": doc, "raw": raw}


# --------------------------------------------------------------------------- method runners
# A runner is (question, source=None) -> (hits, timings): hits = [(chunk_metadata, score)] best
# first, timings = {stage: ms}. Chunk metadata carries source, path, heading_path, chunk_id and,
# when known, occurrences (filled from the local chunk set, since OpenSearch does not store them).


def _ms(t: float) -> float:
    return (time.perf_counter() - t) * 1000


def chunk_meta(c) -> dict:
    return {
        "chunk_id": c.id,
        "source": c.source,
        "source_group": c.source_group,
        "path": c.path,
        "heading_path": c.heading_path,
        "occurrences": c.occurrences,
    }


def fts5_runner(chunks):
    """In-memory FTS5 (porter unicode61) over the same chunks the index was built from."""
    con = sqlite3.connect(":memory:", check_same_thread=False)
    con.execute(
        "CREATE VIRTUAL TABLE c USING fts5(id UNINDEXED, body, tokenize='porter unicode61')"
    )
    con.executemany("INSERT INTO c VALUES (?, ?)", [(c.id, c.text) for c in chunks])
    meta = {c.id: chunk_meta(c) for c in chunks}

    def run(question: str, source: str | None = None):
        t = time.perf_counter()
        tokens = re.findall(r"\w+", question[:500])[:32]  # quoted, so FTS5 operators are words
        rows = []
        if tokens:
            rows = con.execute(
                "SELECT id, rank FROM c WHERE c MATCH ? ORDER BY rank LIMIT ?",
                (" OR ".join(f'"{x}"' for x in tokens), 50 if source else TOP),
            ).fetchall()
        hits = [
            (meta[i], -rank) for i, rank in rows if not source or meta[i]["source_group"] == source
        ]
        return hits[:TOP], {"search": _ms(t)}

    return run


def bm25_runner(client, index: str, chunk_map: dict | None = None):
    """BM25 over OpenSearch with the same `match` query as rtdp.rag.search."""

    def run(question: str, source: str | None = None):
        t = time.perf_counter()
        bool_q: dict = {"must": [{"match": {"text": question[:500]}}]}
        if source:
            bool_q["filter"] = [{"term": {"source_group": source}}]
        res = client.search(
            index=index, body={"size": TOP, "query": {"bool": bool_q}}, request_timeout=10
        )
        hits = []
        for h in res["hits"]["hits"]:
            cid = h["_source"].get("chunk_id") or h["_id"]
            md = dict((chunk_map or {}).get(cid) or {k: h["_source"].get(k, "") for k in _KEYS})
            md["chunk_id"] = cid
            hits.append((md, float(h["_score"])))
        return hits, {"bm25": _ms(t)}

    return run


_KEYS = ("source", "path", "heading_path")


def _built_versions(conn) -> list:
    from rtdp.rag import search as rs
    from rtdp.rag.store import Stores

    st = Stores(conn["index"], None, conn["prefix"], None, os_bulk=lambda *a, **k: None)
    try:
        return st.read_meta(_request_timeout=rs.PINE_TIMEOUT)["versions"]
    except Exception as exc:
        raise rs.RagUnavailable(
            f"Pinecone _meta read failed: {type(exc).__name__}", "meta"
        ) from None


def pinecone_runners(settings, chunk_map: dict, methods, throttle, version=None, sleep=time.sleep):
    """dense / hybrid / hybrid_rerank from rtdp.rag.search internals; legs shared per question.

    `version` is the candidate build to score (it must be built); None scores the active one."""
    from rtdp.rag import search as rs

    conn = rs._connect(settings)
    if version is None:
        ver = rs._active_version(conn)
    else:
        ver = version
        if ver not in _built_versions(conn):
            raise rs.RagUnavailable(
                f"version {ver} is not built; run `rtdp docs-index build`", "no_version"
            )
    from langchain_pinecone import PineconeVectorStore

    vs = PineconeVectorStore(
        index=conn["index"], embedding=conn["embed"], namespace=f"v{ver}", text_key="text"
    )
    legs: dict[tuple, tuple] = {}
    need_bm25 = bool({"hybrid", "hybrid_rerank"} & set(methods))

    def md_of(d):
        cid = d.metadata.get("chunk_id") or d.id
        md = dict(chunk_map.get(cid) or {k: d.metadata.get(k, "") for k in _KEYS})
        md["chunk_id"] = cid
        d.metadata["chunk_id"] = cid
        return md

    def get_legs(question, source):
        key = (question, source)
        if key not in legs:
            t = time.perf_counter()
            kw = {"k": rs.LEG_K}
            if source:
                kw["filter"] = {"source_group": {"$eq": source}}
            scored = vs.similarity_search_with_score(question[:500], **kw)
            dense = [d for d, _ in scored]
            md_dense = [(md_of(d), float(s)) for d, s in scored]
            t_dense = _ms(t)
            bm25, t_bm25 = None, 0.0
            if conn["os"] is not None and need_bm25:
                t = time.perf_counter()
                bm25 = rs._bm25(conn, ver, question[:500], source)
                for d in bm25:
                    md_of(d)
                t_bm25 = _ms(t)
            legs[key] = (dense, md_dense, bm25, {"dense": t_dense, "bm25": t_bm25})
        return legs[key]

    def fused_of(question, source):
        dense, _, bm25, tm = get_legs(question, source)
        t = time.perf_counter()
        ens = rs._ensemble(dense, bm25)
        fused = ens.invoke("")[: rs.MAX_CANDIDATES]
        return ens, fused, {**tm, "fuse": _ms(t)}

    def rrf(fused, dense, bm25):
        score: dict[str, float] = defaultdict(float)
        for lst in (dense, bm25 or []):
            for rank, d in enumerate(lst, start=1):
                score[d.metadata["chunk_id"]] += 1.0 / (rs.RRF_C + rank)
        # EnsembleRetriever weights each of its two legs 0.5, so its score is half this sum.
        for k in score:
            score[k] *= 0.5
        return [(md_of(d), score[d.metadata["chunk_id"]]) for d in fused]

    last = {"t": 0.0}

    class _Recorder:  # keeps the rerank scores, which the compressor does not return
        def rerank(self, **kw):
            res = conn["infer"].rerank(**kw)
            self.data = res.data
            return res

    def dense_run(question, source=None):
        _, md_dense, _, tm = get_legs(question, source)
        return md_dense[:TOP], {"dense": tm["dense"]}

    def hybrid_run(question, source=None):
        _, fused, tm = fused_of(question, source)
        dense, _, bm25, _ = get_legs(question, source)
        return rrf(fused, dense, bm25)[:TOP], tm

    def rerank_run(question, source=None):
        ens, fused, tm = fused_of(question, source)
        wait = last["t"] + throttle - time.monotonic()
        if wait > 0:
            sleep(wait)  # rate limit sits outside the timed call
        last["t"] = time.monotonic()
        rec = _Recorder()
        t = time.perf_counter()
        docs = rs._rerank({**conn, "infer": rec}, ens, question[:500], TOP)
        tm = {**tm, "rerank": _ms(t)}
        scores = [r["score"] if isinstance(r, dict) else r.score for r in rec.data]
        return [(md_of(d), float(s)) for d, s in zip(docs, scores, strict=False)][:TOP], tm

    all_runners = {"dense": dense_run, "hybrid": hybrid_run, "hybrid_rerank": rerank_run}
    return {m: all_runners[m] for m in methods if m in all_runners}, ver, conn


# --------------------------------------------------------------------------- LangSmith


def _evaluators():
    def make(key, name):
        def ev(outputs: dict, reference_outputs: dict) -> dict:
            if not reference_outputs.get("gold"):  # unanswerable: reported separately
                return {"key": key, "score": None}
            return {"key": key, "score": question_scores(outputs["relevant"])[name]}

        ev.__name__ = key.replace("@", "_at_")
        return ev

    return [make("recall@1", "recall@1"), make("recall@5", "recall@5"), make("mrr", "mrr")]


# langsmith 0.14.11 words its errors several ways ("Failed to GET /x", "Authentication failed
# for /x", "Server error (500) caused failure to POST /x"); each embeds requests' "NNN ... Error".
_LS_STATUS = re.compile(r"\b([1-5]\d\d) (?:Client|Server) Error")
_LS_OP = re.compile(r"\b(?:(GET|POST|PUT|PATCH|DELETE) |for )(/[\w/-]*)")


def _ls_reason(exc: Exception) -> str:
    """Exception class plus method, path and HTTP status: never the body, URL query or headers."""
    text = str(exc)
    op, code = _LS_OP.search(text), _LS_STATUS.search(text)
    where = " ".join(x for x in op.groups() if x) if op else ""
    detail = "; ".join(x for x in (where, code and f"HTTP {code[1]}") if x)
    return f"{type(exc).__name__} ({detail})" if detail else type(exc).__name__


def upload(client, questions: list[dict], sha: str, raw: dict, log=print) -> dict:
    """Dataset (reused if present) and one experiment per method. Never raises; failures -> None.

    Uses installed langsmith 0.14.11: Client.has_dataset / create_dataset / create_examples
    (client.py), Client.evaluate (client.py:10131; `langsmith.evaluation.evaluate` is the
    deprecated import path, evaluation/__init__.py) and ExperimentResults.url (_runner.py:578).
    Results are uploaded (`upload_results=True`, the default; `False` would keep them local)."""
    info = {"dataset": None, "experiments": {m: None for m in raw}}
    name = f"rtdp-retrieval-eval-{sha[:8]}"
    try:
        if client.has_dataset(dataset_name=name):
            have = sum(1 for _ in client.list_examples(dataset_name=name))
            if have != len(questions):  # half-created earlier run: start over
                client.delete_dataset(dataset_name=name)
        if not client.has_dataset(dataset_name=name):
            client.create_dataset(
                name, description="Frozen docs-retrieval questions (rtdp Stage F); source: git."
            )
            client.create_examples(
                dataset_name=name,
                inputs=[{"id": q["id"], "question": q["question"]} for q in questions],
                outputs=[{"gold": q["gold"], "tag": q["tag"]} for q in questions],
                metadata=[{"source": q["source"], "tag": q["tag"]} for q in questions],
            )
        info["dataset"] = name
    except Exception as exc:
        log(f"LangSmith dataset step failed: {_ls_reason(exc)}")
        return info
    gold = {q["id"]: q["gold"] for q in questions}
    for method, results in raw.items():
        try:

            def target(inputs: dict, results=results) -> dict:
                r = results[inputs["id"]]
                return {
                    "chunk_ids": [m["chunk_id"] for m, _ in r["hits"]],
                    "relevant": [is_relevant(m, gold[inputs["id"]]) for m, _ in r["hits"]],
                }

            res = client.evaluate(
                target,
                data=name,
                evaluators=_evaluators(),
                experiment_prefix=f"rtdp-retrieval-{method}",
                metadata={"method": method, "questions_sha256": sha},
                max_concurrency=2,
            )
            info["experiments"][method] = res.url
        except Exception as exc:
            log(f"LangSmith experiment {method} failed: {_ls_reason(exc)}")
    return info


# --------------------------------------------------------------------------- main


def _fail(msg: str) -> int:
    print(msg, file=sys.stderr)
    return 2


def _positive(text: str) -> float:
    v = float(text)
    if v <= 0:
        raise argparse.ArgumentTypeError("must be > 0")
    return v


def main(
    argv: list[str] | None = None,
    *,
    settings=None,
    runners=None,
    client=None,
    retry_delay: float = 60.0,
    sleep=time.sleep,
) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS)
    p.add_argument("--out", type=Path, default=DEFAULT_OUT)
    p.add_argument(
        "--methods", default=",".join(METHODS), help="comma list of: " + ",".join(METHODS)
    )
    p.add_argument(
        "--build-dir", type=Path, default=None, help="docs build dir (default: settings)"
    )
    p.add_argument("--upload", action=argparse.BooleanOptionalAction, default=False)
    p.add_argument("--rerank-rpm", type=_positive, default=30.0, help="rerank calls/min cap (>0)")
    args = p.parse_args(argv)

    methods = [m for m in args.methods.split(",") if m]
    if not methods or set(methods) - set(METHODS):
        return _fail(f"--methods must be a subset of {','.join(METHODS)}")
    try:
        questions, sha = load_questions(args.questions)
    except (OSError, ValueError) as exc:
        return _fail(f"questions file: {exc}")
    if settings is None:
        from rtdp.config import Settings

        settings = Settings()
    key = settings.langsmith_api_key
    if args.upload and not (key and key.get_secret_value()):
        return _fail("--upload needs RTDP_LANGSMITH_API_KEY")

    index_version = None
    if runners is None:  # real services
        from rtdp.rag.build import version_of
        from rtdp.rag.chunk import chunk_sections
        from rtdp.rag.parse import iter_corpus
        from rtdp.rag.sources import load_manifest

        build_dir = Path(args.build_dir or settings.docs_build_dir)
        chunks = chunk_sections(iter_corpus(build_dir, load_manifest(), REPO_ROOT))
        if not chunks:
            return _fail(f"no chunks under {build_dir}; run `rtdp docs-index fetch`")
        chunk_map = {c.id: chunk_meta(c) for c in chunks}
        runners, index_version = {}, version_of(chunks)
        if "fts5" in methods:
            runners["fts5"] = fts5_runner(chunks)
        if set(methods) & {"dense", "hybrid", "hybrid_rerank"}:
            from rtdp.rag.search import RagUnavailable

            try:
                pine, ver, conn = pinecone_runners(
                    settings,
                    chunk_map,
                    [m for m in methods if m != "fts5"],
                    60.0 / args.rerank_rpm,
                    version=index_version,
                )
            except RagUnavailable as exc:
                return _fail(f"hybrid retrieval unavailable: {exc.reason}")
            if "bm25" in methods or "hybrid" in methods or "hybrid_rerank" in methods:
                if conn["os"] is None:
                    return _fail("OpenSearch is not configured (RTDP_DOCS_OPENSEARCH_URL/_AUTH)")
            runners.update(pine)
            if "bm25" in methods:
                runners["bm25"] = bm25_runner(
                    conn["os"], f"{settings.docs_index_prefix}-v{ver}", chunk_map
                )
        elif "bm25" in methods:  # BM25 alone needs OpenSearch only, not Pinecone
            from rtdp.rag.store import _os_client

            auth, url = settings.docs_opensearch_auth, settings.docs_opensearch_url
            if not (url and auth):
                return _fail("OpenSearch is not configured (RTDP_DOCS_OPENSEARCH_URL/_AUTH)")
            name = f"{settings.docs_index_prefix}-v{index_version}"
            try:
                client = _os_client(url, auth.get_secret_value())
                exists = client.indices.exists(index=name)
            except Exception as exc:
                return _fail(f"OpenSearch unavailable: {type(exc).__name__}")
            if not exists:
                return _fail(f"version {index_version} is not built; run `rtdp docs-index build`")
            runners["bm25"] = bm25_runner(client, name, chunk_map)
        runners = {m: runners[m] for m in methods if m in runners}

    args.out.parent.mkdir(parents=True, exist_ok=True)
    partial = args.out.with_name(args.out.name + ".partial.jsonl")
    out = run_eval(
        questions, sha, runners, index_version,
        checkpoint=partial, retry_delay=retry_delay, sleep=sleep,
    )  # fmt: skip
    doc, raw = out["doc"], out["raw"]
    args.out.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    partial.unlink(missing_ok=True)
    print(f"Wrote {args.out}")
    if args.upload:
        if client is None:
            from langsmith import Client

            client = Client(api_key=key.get_secret_value(), api_url=LANGSMITH_API_URL)
        doc["langsmith"] = upload(client, questions, sha, raw)
        args.out.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        print(f"Updated {args.out} with LangSmith links")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
