"""Versioned docs index build, promote, rollback and status (Stage F, build side)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from array import array
from dataclasses import dataclass
from pathlib import Path

from .chunk import EMBED_MODEL, Chunk, chunk_sections
from .parse import iter_corpus
from .store import EMBED_BATCH, StoreError, Stores


class PromotionRefused(RuntimeError):
    pass


class RetentionFailed(RuntimeError):
    """The pointer moved but cleanup of old versions failed."""

    def __init__(self, version: str, detail: str):
        super().__init__(f"promoted {version}; retention failed: {detail}")
        self.version = version


@dataclass
class BuildResult:
    version: str
    chunks: int
    embedded: int
    cached: int
    tokens_estimate: int
    built: bool


VISIBLE_TIMEOUT_S = 120
VISIBLE_POLL_S = 2


def version_of(chunks: list[Chunk]) -> str:
    """Hash of the chunk ids plus the stored metadata, so a url or licence fix is a new version."""
    rows = sorted(
        "|".join((c.id, c.url, c.licence, c.heading_path, c.source, c.path, c.source_group))
        for c in chunks
    )
    return hashlib.sha256((EMBED_MODEL + "\n".join(rows)).encode()).hexdigest()[:12]


def wait_visible(
    stores: Stores, version: str, n: int, *, timeout=VISIBLE_TIMEOUT_S, sleep=None,
    clock=None,
) -> None:  # fmt: skip
    """Block until Pinecone reports n vectors for the version (it is eventually consistent)."""
    sleep, clock = sleep or time.sleep, clock or time.monotonic  # resolved late so tests can patch
    end = clock() + timeout
    while stores.pine_counts().get(f"v{version}") != n:
        if clock() >= end:
            raise StoreError(
                f"Pinecone namespace v{version} did not reach {n} vectors within {timeout}s"
            )
        sleep(VISIBLE_POLL_S)


class EmbedCache:
    """SQLite cache of embeddings keyed by (chunk hash, model)."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS embeddings (chunk_hash TEXT, model TEXT, vector BLOB, "
            "PRIMARY KEY (chunk_hash, model))"
        )

    def get(self, chunk_hash: str) -> list[float] | None:
        row = self.db.execute(
            "SELECT vector FROM embeddings WHERE chunk_hash=? AND model=?",
            (chunk_hash, EMBED_MODEL),
        ).fetchone()
        return list(array("f", row[0])) if row else None

    def put(self, chunk_hash: str, vector: list[float]) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO embeddings VALUES (?,?,?)",
            (chunk_hash, EMBED_MODEL, array("f", vector).tobytes()),
        )

    def commit(self) -> None:
        self.db.commit()

    def close(self) -> None:
        self.db.close()


def build(
    stores: Stores, build_dir: Path, manifest: dict, repo_root: Path, only: set[str] | None = None
) -> BuildResult:
    """Chunk, embed (cache-aware) and write a new version. Does NOT promote."""
    chunks = chunk_sections(iter_corpus(build_dir, manifest, repo_root, only))
    if not chunks:
        raise PromotionRefused(f"no chunks found under {build_dir}; run `rtdp docs-index fetch`")
    version = version_of(chunks)
    n = len(chunks)
    if stores.pine_counts().get(f"v{version}") == n and stores.os_count(version) == n:
        m = stores.read_meta()
        if version not in m["versions"]:
            stores.write_meta(m["active"], m["previous"], [*m["versions"], version])
        return BuildResult(version, n, 0, n, 0, False)
    cache = EmbedCache(Path(build_dir) / "embed_cache.sqlite")
    try:
        vectors: dict[str, list[float]] = {}
        todo: list[Chunk] = []
        for c in chunks:
            v = cache.get(c.id)
            if v is None:
                todo.append(c)
            else:
                vectors[c.id] = v
        for i in range(0, len(todo), EMBED_BATCH):
            part = todo[i : i + EMBED_BATCH]
            for c, v in zip(part, stores.embed_texts([c.text for c in part]), strict=True):
                cache.put(c.id, v)
                vectors[c.id] = v
            cache.commit()  # keep finished batches if a later one fails
    finally:
        cache.close()
    stores.upsert(version, chunks, [vectors[c.id] for c in chunks])
    stores.rebuild_os(version, chunks)  # refreshes the index
    if stores.os_count(version) != n:
        raise StoreError(f"OpenSearch index for v{version} does not hold {n} documents")
    wait_visible(stores, version, n)
    m = stores.read_meta()
    if version not in m["versions"]:
        stores.write_meta(m["active"], m["previous"], [*m["versions"], version])
    tokens = sum(len(c.text) for c in todo) // 4
    return BuildResult(version, n, len(todo), n - len(todo), tokens, True)


def guard(eval_data: dict) -> tuple[bool, float, float, float]:
    """Refuse when hybrid+rerank recall@5's upper bound is below the better baseline's point."""
    methods = eval_data["methods"]
    hi = methods["hybrid_rerank"]["recall@5"]["ci95"][1]
    fts, bm25 = methods["fts5"]["recall@5"]["point"], methods["bm25"]["recall@5"]["point"]
    return hi >= max(fts, bm25), hi, fts, bm25


def promote(stores: Stores, eval_path: Path, version: str | None = None) -> str:
    try:
        doc = json.loads(Path(eval_path).read_text(encoding="utf-8"))
        ok, hi, fts, bm25 = guard(doc)
        scored = doc.get("index_version")
    except (OSError, KeyError, IndexError, TypeError, ValueError) as e:
        raise PromotionRefused(f"unreadable eval file {eval_path}: {type(e).__name__}") from None
    if not ok:
        raise PromotionRefused(
            f"hybrid_rerank recall@5 upper bound {hi:.3f} is below the better baseline "
            f"(fts5 {fts:.3f}, bm25 {bm25:.3f})"
        )
    m = stores.read_meta()
    version = version or scored
    if version not in m["versions"]:
        raise PromotionRefused(f"unknown version {version!r}; built: {m['versions']}")
    if scored != version:
        raise PromotionRefused(f"eval scored version {scored!r}, not {version!r}; re-run the eval")
    if version != m["active"]:
        m = {"active": version, "previous": m["active"], "versions": m["versions"]}
        stores.write_meta(m["active"], m["previous"], m["versions"])
    try:
        stores.drop_old(m)
    except Exception as e:
        raise RetentionFailed(
            version, str(e) if isinstance(e, StoreError) else type(e).__name__
        ) from None
    return version


def rollback(stores: Stores) -> str:
    m = stores.read_meta()
    if not m["previous"]:
        raise PromotionRefused("no previous version to roll back to")
    stores.write_meta(m["previous"], m["active"], m["versions"])
    return m["previous"]


def status(stores: Stores) -> dict:
    m = stores.read_meta()
    pine = stores.pine_counts()
    m["counts"] = {
        v: {"pinecone": pine.get(f"v{v}"), "opensearch": stores.os_count(v)} for v in m["versions"]
    }
    return m
