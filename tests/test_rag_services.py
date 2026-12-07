"""Real OpenSearch container checks (CI `rag-services` job; plain http, security plugin off).

Set RTDP_TEST_OPENSEARCH_URL (e.g. http://localhost:9200) to run. Pinecone Local is end-of-life,
so Pinecone is covered by fakes in test_rag_build.py instead. The index lifecycle goes through
the repo's own `Stores` (rebuild, count, drop); ranking uses a raw BM25 search until task 5.
"""

import os

import pytest

pytest.importorskip("opensearchpy")
from opensearchpy import OpenSearch  # noqa: E402

from rtdp.rag.chunk import Chunk  # noqa: E402
from rtdp.rag.store import Stores  # noqa: E402

URL = os.environ.get("RTDP_TEST_OPENSEARCH_URL")
pytestmark = [
    pytest.mark.rag_services,
    pytest.mark.skipif(not URL, reason="RTDP_TEST_OPENSEARCH_URL not set"),
]

PREFIX, VER = "rtdp-docs-test", "t1"


@pytest.fixture
def stores():
    c = OpenSearch(hosts=[URL], use_ssl=False)
    s = Stores(None, c, PREFIX, None)
    s.drop_os(VER)
    yield s
    s.drop_os(VER)


def test_versioned_index_bm25_filter_and_delete(stores):
    texts = [("project", "Iceberg snapshots allow time travel queries")] + [
        ("aim", f"Airspace class {i} requires radio contact") for i in range(9)
    ]
    chunks = [
        Chunk(f"id{i}", t, s, f"{s}/{i}.md", "u", "H", "lic") for i, (s, t) in enumerate(texts)
    ]
    chunks.append(Chunk("id10", "Radio stack notes", "stack/duckdb", "x.md", "u", "H", "lic"))
    assert stores.os_count(VER) is None
    stores.rebuild_os(VER, chunks)
    assert stores.os_count(VER) == 11
    stores.rebuild_os(VER, chunks)  # rebuild replaces, never duplicates
    assert stores.os_count(VER) == 11
    idx, client = stores.os_index(VER), stores.os
    hits = client.search(index=idx, body={"query": {"match": {"text": "snapshot time travel"}}})
    assert hits["hits"]["hits"][0]["_id"] == "id0"
    body = {
        "query": {
            "bool": {
                "must": {"match": {"text": "radio"}},
                "filter": {"term": {"source_group": "aim"}},
            }
        }
    }
    assert client.search(index=idx, body=body)["hits"]["total"]["value"] == 9
    body["query"]["bool"]["filter"]["term"]["source_group"] = "project"
    assert client.search(index=idx, body=body)["hits"]["total"]["value"] == 0
    body["query"]["bool"]["must"]["match"]["text"] = "stack notes"
    body["query"]["bool"]["filter"]["term"]["source_group"] = "stack"
    assert [h["_id"] for h in client.search(index=idx, body=body)["hits"]["hits"]] == ["id10"]
    stores.drop_os(VER)
    assert stores.os_count(VER) is None


def test_eval_runner_fts5_and_bm25_write_json(stores, tmp_path):
    import importlib.util
    import json
    import sys
    from pathlib import Path

    from rtdp.config import Settings

    scripts = Path(__file__).resolve().parents[1] / "scripts"
    sys.path.insert(0, str(scripts))
    spec = importlib.util.spec_from_file_location("retrieval_eval", scripts / "retrieval_eval.py")
    ev = importlib.util.module_from_spec(spec)
    sys.modules["retrieval_eval"] = ev
    spec.loader.exec_module(ev)

    texts = ["Iceberg snapshots allow time travel queries"] + [
        f"Airspace class {i} requires radio contact" + (" zebracrossing" if i == 3 else "")
        for i in range(9)
    ]
    chunks = [
        Chunk(f"id{i}", t, "project", f"{i}.md", "u", "H", "lic") for i, t in enumerate(texts)
    ]
    stores.rebuild_os(VER, chunks)
    qs = [
        {"id": "q1", "question": "time travel snapshots", "source": "project",
         "tag": "paraphrase", "gold": [{"source": "project", "path": "0.md", "heading_path": "H"}]},
        {"id": "q2", "question": "radio contact zebracrossing", "source": "project",
         "tag": "identifier", "gold": [{"source": "project", "path": "3.md", "heading_path": "H"}]},
        {"id": "q3", "question": "banana bread", "source": "project",
         "tag": "unanswerable", "gold": []},
    ]  # fmt: skip
    qpath, out = tmp_path / "q.json", tmp_path / "out.json"
    qpath.write_text(json.dumps({"version": 1, "questions": qs}), encoding="utf-8")
    runners = {
        "fts5": ev.fts5_runner(chunks),
        "bm25": ev.bm25_runner(stores.os, stores.os_index(VER)),
    }
    code = ev.main(
        ["--questions", str(qpath), "--out", str(out), "--methods", "fts5,bm25", "--no-upload"],
        settings=Settings(),
        runners=runners,
    )
    doc = json.loads(out.read_text())
    assert code == 0 and set(doc["methods"]) == {"fts5", "bm25"}
    assert doc["methods"]["bm25"]["recall@5"]["point"] == 1.0


def test_build_twice_second_build_embeds_nothing(tmp_path, monkeypatch):
    """Real OpenSearch, fake Pinecone index and embedder (Pinecone Local is end-of-life).
    Covers the already-built shortcut only; the embed cache is tested with fakes in test_rag_build.
    """
    from types import SimpleNamespace

    pytest.importorskip("langchain_text_splitters")
    from rtdp.rag import build as rb
    from rtdp.rag.parse import Section

    class FakePine:
        def __init__(self):
            self.ns = {}

        def upsert(self, vectors, namespace):
            self.ns.setdefault(namespace, {}).update({v["id"]: v for v in vectors})

        def fetch(self, ids, namespace):
            got = {
                i: SimpleNamespace(metadata=self.ns[namespace][i]["metadata"])
                for i in ids
                if i in self.ns.get(namespace, {})
            }
            return SimpleNamespace(vectors=got)

        def describe_index_stats(self):
            return SimpleNamespace(
                namespaces={k: {"vector_count": len(v)} for k, v in self.ns.items()}
            )

    calls = []

    def embed(texts):
        calls.extend(texts)
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    rows = [
        ("project", f"{n}.md", f"u/{n}", "lic", Section(n, f"text about {n} and snapshots"))
        for n in ("a", "b", "c")
    ]
    monkeypatch.setattr(rb, "iter_corpus", lambda *a, **k: iter(rows))
    s = Stores(FakePine(), OpenSearch(hosts=[URL], use_ssl=False), PREFIX, embed)
    r1 = rb.build(s, tmp_path, {}, tmp_path)
    try:
        assert (r1.built, r1.embedded, r1.chunks) == (True, 3, 3)
        assert s.os_count(r1.version) == 3
        r2 = rb.build(s, tmp_path, {}, tmp_path)
        assert (r2.built, r2.embedded, r2.version) == (False, 0, r1.version)
        assert len(calls) == 3  # the second build embedded nothing
    finally:
        s.drop_os(r1.version)
