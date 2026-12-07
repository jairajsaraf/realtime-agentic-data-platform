"""Pinecone + OpenSearch stores and the `_meta` version pointer (Stage F build side).

Pinecone has no alias, so one record in the `_meta` namespace points at the active version.
Credentials never appear in raised errors: failures are re-raised naming the host only.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit

from .chunk import EMBED_DIM, EMBED_MODEL, Chunk

META_NS = "_meta"
META_ID = "active"
EMBED_BATCH = 96
# Starter allows 250K passage tokens/min (about five full batches), then answers 429; wait it out.
# A monthly-quota 429 looks the same, so the retries stay bounded.
EMBED_RETRIES = 10
EMBED_RETRY_S = 20.0


class PineconeInferenceEmbeddings:
    """Duck-typed embeddings (embed_documents/embed_query) over pinecone's inference.embed.

    Replaces langchain-pinecone 0.2.13 embeddings: its validator needs pinecone>=7's
    inference.list_models, absent from the pinned 6.0.2. No network call on construction.
    """

    def __init__(self, client):
        self._inference = client.inference

    def _embed(self, texts: list[str], input_type: str) -> list[list[float]]:
        res = self._inference.embed(
            model=EMBED_MODEL,
            inputs=texts,
            parameters={"input_type": input_type, "truncate": "END"},
        )
        return [list(d["values"] if isinstance(d, dict) else d.values) for d in res.data]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), EMBED_BATCH):
            out += self._embed(texts[i : i + EMBED_BATCH], "passage")
        return out

    def embed_query(self, text: str) -> list[float]:
        return self._embed([text], "query")[0]


UPSERT_BATCH = 100  # hard max records per upsert
UPSERT_BYTES = 1_500_000  # Pinecone caps a request at 2 MB; stay well under
_META_VECTOR = [1.0 / EMBED_DIM**0.5] * EMBED_DIM  # cosine rejects zero vectors

INDEX_BODY = {
    "settings": {"number_of_shards": 1, "number_of_replicas": 0},  # single-node domain
    "mappings": {
        "properties": {
            "text": {"type": "text", "analyzer": "english"},
            "source": {"type": "keyword"},
            "source_group": {"type": "keyword"},
            "path": {"type": "keyword"},
            "chunk_id": {"type": "keyword"},
            "heading_path": {"type": "text", "index": False},
            "url": {"type": "text", "index": False},
        }
    },
}


class StoreError(RuntimeError):
    pass


@contextmanager
def guarded(op: str, host: str) -> Iterator[None]:
    """Re-raise any failure without its message (it may hold a URL or credentials)."""
    try:
        yield
        return
    except Exception as exc:
        exc.args = ()  # the original stays in __context__; scrub what it carried
        exc.__traceback__ = None
        status = getattr(exc, "status", None)  # an HTTP code is safe to report
        code = f" (HTTP {status})" if isinstance(status, int) else ""
        err = StoreError(f"{op} failed against {host}: {type(exc).__name__}{code}")
    raise err from None


def upsert_batches(recs: list[dict]) -> Iterator[list[dict]]:
    """Yield batches of at most UPSERT_BATCH records and about UPSERT_BYTES of JSON."""
    batch: list[dict] = []
    size = 0
    for r in recs:
        n = len(json.dumps(r))
        if batch and (len(batch) >= UPSERT_BATCH or size + n > UPSERT_BYTES):
            yield batch
            batch, size = [], 0
        batch.append(r)
        size += n
    if batch:
        yield batch


def meta_metadata(chunk: Chunk) -> dict:
    """Pinecone metadata allows only scalars and string lists, so occurrences become JSON."""
    return {
        "source": chunk.source,
        "source_group": chunk.source_group,
        "path": chunk.path,
        "url": chunk.url,
        "heading_path": chunk.heading_path[:1000],
        "licence": chunk.licence,
        "text": chunk.text,
        "occurrences": json.dumps(chunk.occurrences),
        "occurrence_count": chunk.occurrence_count,
    }


def os_doc(chunk: Chunk, index: str) -> dict:
    return {
        "_index": index,
        "_id": chunk.id,
        "chunk_id": chunk.id,
        "text": chunk.text,
        "source": chunk.source,
        "source_group": chunk.source_group,
        "path": chunk.path,
        "heading_path": chunk.heading_path,
        "url": chunk.url,
    }


class Stores:
    """Pinecone index (vectors per `v<ver>` namespace) plus OpenSearch (`<prefix>-v<ver>`)."""

    def __init__(
        self, pine_index, os_client, prefix: str, embed, os_bulk=None, os_host="opensearch"
    ):
        self.pine, self.os, self.prefix, self.embed = pine_index, os_client, prefix, embed
        self.os_host = os_host
        if os_bulk is None:
            from opensearchpy import helpers

            os_bulk = helpers.bulk
        self.os_bulk = os_bulk

    def os_index(self, version: str) -> str:
        return f"{self.prefix}-v{version}"

    # --- vectors ---
    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        with guarded("embed", "pinecone"):
            for i in range(0, len(texts), EMBED_BATCH):
                out += self._embed_retrying(texts[i : i + EMBED_BATCH])
        return out

    def _embed_retrying(self, batch: list[str]) -> list[list[float]]:
        for attempt in range(EMBED_RETRIES):
            try:
                return self.embed(batch)
            except Exception as exc:
                if getattr(exc, "status", None) != 429 or attempt == EMBED_RETRIES - 1:
                    raise
                time.sleep(EMBED_RETRY_S)  # looked up per call so tests can patch it
        raise AssertionError("unreachable")

    def upsert(self, version: str, chunks: list[Chunk], vectors: list[list[float]]) -> None:
        recs = [
            {"id": c.id, "values": v, "metadata": meta_metadata(c)}
            for c, v in zip(chunks, vectors, strict=True)
        ]
        with guarded("upsert", "pinecone"):
            for batch in upsert_batches(recs):
                self.pine.upsert(vectors=batch, namespace=f"v{version}")

    def pine_counts(self) -> dict[str, int]:
        with guarded("stats", "pinecone"):
            ns = self.pine.describe_index_stats().namespaces
        return {
            k: int(v["vector_count"] if isinstance(v, dict) else v.vector_count)
            for k, v in ns.items()
        }

    def drop_pine(self, version: str) -> None:
        with guarded("delete", "pinecone"):
            self.pine.delete(delete_all=True, namespace=f"v{version}")

    # --- OpenSearch ---
    def os_count(self, version: str) -> int | None:
        with guarded("count", self.os_host):
            if not self.os.indices.exists(index=self.os_index(version)):
                return None
            return int(self.os.count(index=self.os_index(version))["count"])

    def rebuild_os(self, version: str, chunks: list[Chunk]) -> None:
        idx = self.os_index(version)
        with guarded("index", self.os_host):
            if self.os.indices.exists(index=idx):
                self.os.indices.delete(index=idx)
            self.os.indices.create(index=idx, body=INDEX_BODY)
            self.os_bulk(self.os, (os_doc(c, idx) for c in chunks), max_retries=3)
            self.os.indices.refresh(index=idx)

    def drop_os(self, version: str) -> None:
        with guarded("delete", self.os_host):
            self.os.indices.delete(index=self.os_index(version), ignore_unavailable=True)

    # --- _meta pointer ---
    def read_meta(self, **fetch_kw) -> dict:
        """`fetch_kw` goes to Index.fetch (the search side passes `_request_timeout`)."""
        with guarded("fetch _meta", "pinecone"):
            vecs = self.pine.fetch(ids=[META_ID], namespace=META_NS, **fetch_kw).vectors
        md = dict(vecs[META_ID].metadata) if META_ID in vecs else {}
        return {
            "active": md.get("active") or None,
            "previous": md.get("previous") or None,
            "versions": list(md.get("versions") or []),
        }

    def write_meta(self, active: str | None, previous: str | None, versions: list[str]) -> None:
        md = {"active": active or "", "previous": previous or "", "versions": versions}
        with guarded("write _meta", "pinecone"):
            self.pine.upsert(
                vectors=[{"id": META_ID, "values": _META_VECTOR, "metadata": md}],
                namespace=META_NS,
            )

    def drop_old(self, m: dict) -> list[str]:
        """Retention on the meta just written: keep the last two built versions plus active and
        previous; delete the rest. Takes the meta as an argument so a stale read cannot undo it."""
        keep = set(m["versions"][-2:]) | {v for v in (m["active"], m["previous"]) if v}
        gone = [v for v in m["versions"] if v not in keep]
        for v in gone:
            self.drop_pine(v)
            self.drop_os(v)
        if gone:
            self.write_meta(m["active"], m["previous"], [v for v in m["versions"] if v in keep])
        return gone


def _os_client(url: str, auth: str | None):
    """OpenSearch client, basic auth (`auth` = "user:password"); shared with search.py."""
    from opensearchpy import OpenSearch, RequestsHttpConnection

    u = urlsplit(url)
    https = u.scheme == "https"
    user, _, pw = (auth or "").partition(":")
    return OpenSearch(
        hosts=[{"host": u.hostname or "opensearch", "port": u.port or (443 if https else 80)}],
        http_auth=(user, pw) if auth else None,
        use_ssl=https,
        verify_certs=https,
        connection_class=RequestsHttpConnection,
    )


def make_stores(settings, build: bool = False) -> Stores:
    """Real Pinecone + OpenSearch clients from Settings; raises StoreError if unconfigured.

    Only `build` creates the Pinecone index and the embedder; other commands open the existing
    index and fail clearly if it is missing."""
    from pinecone import Pinecone, ServerlessSpec

    if not (settings.docs_pinecone_api_key and settings.docs_opensearch_url):
        raise StoreError(
            "set RTDP_DOCS_PINECONE_API_KEY, RTDP_DOCS_OPENSEARCH_URL and RTDP_DOCS_OPENSEARCH_AUTH"
        )
    key = settings.docs_pinecone_api_key
    url = urlsplit(settings.docs_opensearch_url)
    auth = settings.docs_opensearch_auth
    name = settings.docs_index_prefix
    emb = None
    with guarded("connect", "pinecone"):
        pc = Pinecone(api_key=key.get_secret_value())
        missing = name not in pc.list_indexes().names()
        if missing and build:
            pc.create_index(
                name=name,
                dimension=EMBED_DIM,
                metric="cosine",
                spec=ServerlessSpec(cloud="aws", region="us-east-1"),
            )
            missing = False
        if not missing:
            index = pc.Index(name)
        if build:
            emb = PineconeInferenceEmbeddings(pc).embed_documents
    if missing:
        raise StoreError(
            f"Pinecone index {name!r} does not exist; run `rtdp docs-index build` first"
        )
    host = url.hostname or "opensearch"
    with guarded("connect", host):
        client = _os_client(settings.docs_opensearch_url, auth.get_secret_value() if auth else None)
    return Stores(index, client, name, emb, os_host=host)
