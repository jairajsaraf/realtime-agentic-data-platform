"""Versioned docs index build, promote, rollback and status (Stage F, build side)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from array import array
from dataclasses import dataclass
from pathlib import Path

from .chunk import EMBED_MODEL, Chunk, chunk_sections
from .parse import iter_corpus
from .store import Stores


class PromotionRefused(RuntimeError):
    pass


@dataclass
class BuildResult:
    version: str
    chunks: int
    embedded: int
    cached: int
    tokens_estimate: int
    built: bool


def version_of(chunks: list[Chunk]) -> str:
    return hashlib.sha256(
        (EMBED_MODEL + "\n".join(sorted(c.id for c in chunks))).encode()
    ).hexdigest()[:12]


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
        self.db.commit()

    def close(self) -> None:
        self.db.close()


def build(
    stores: Stores, build_dir: Path, manifest: dict, repo_root: Path, only: set[str] | None = None
) -> BuildResult:
    """Chunk, embed (cache-aware) and write a new version. Does NOT promote."""
    chunks = chunk_sections(iter_corpus(build_dir, manifest, repo_root, only))
    version = version_of(chunks)
    n = len(chunks)
    if stores.pine_counts().get(f"v{version}") == n and stores.os_count(version) == n:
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
        for c, v in zip(todo, stores.embed_texts([c.text for c in todo]), strict=True):
            cache.put(c.id, v)
            vectors[c.id] = v
    finally:
        cache.close()
    stores.upsert(version, chunks, [vectors[c.id] for c in chunks])
    stores.rebuild_os(version, chunks)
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
        ok, hi, fts, bm25 = guard(json.loads(Path(eval_path).read_text(encoding="utf-8")))
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise PromotionRefused(f"unreadable eval file {eval_path}: {type(e).__name__}") from None
    if not ok:
        raise PromotionRefused(
            f"hybrid_rerank recall@5 upper bound {hi:.3f} is below the better baseline "
            f"(fts5 {fts:.3f}, bm25 {bm25:.3f})"
        )
    m = stores.read_meta()
    version = version or (m["versions"][-1] if m["versions"] else None)
    if version not in m["versions"]:
        raise PromotionRefused(f"unknown version {version!r}; built: {m['versions']}")
    if version != m["active"]:
        stores.write_meta(version, m["active"], m["versions"])
    stores.drop_old()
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
