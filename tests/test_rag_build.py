"""Chunking, versioned build, promote/rollback/retention with fakes (no Pinecone/OpenSearch)."""

import json
from types import SimpleNamespace

import pytest

pytest.importorskip("langchain_text_splitters")
pytest.importorskip("opensearchpy")

from rtdp.rag import build as rb  # noqa: E402
from rtdp.rag import store as store_mod  # noqa: E402
from rtdp.rag.chunk import CHUNK_MAX_CHARS, Chunk, chunk_sections  # noqa: E402
from rtdp.rag.parse import Section  # noqa: E402
from rtdp.rag.store import (  # noqa: E402
    INDEX_BODY,
    StoreError,
    Stores,
    guarded,
    meta_metadata,
    os_doc,
    upsert_batches,
)


def row(path, heading, text, source="project"):
    return (source, path, f"u/{path}", "lic", Section(heading, text))


class FakeIndex:
    def __init__(self):
        self.ns: dict[str, dict] = {}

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
        return SimpleNamespace(namespaces={k: {"vector_count": len(v)} for k, v in self.ns.items()})

    def delete(self, delete_all, namespace):
        self.ns.pop(namespace, None)


class FakeIndices:
    def __init__(self, store):
        self.store = store

    def exists(self, index):
        return index in self.store

    def create(self, index, body):
        self.store[index] = []

    def delete(self, index, ignore_unavailable=False):
        self.store.pop(index, None)

    def refresh(self, index):
        pass


class FakeOS:
    def __init__(self):
        self.docs: dict[str, list] = {}
        self.indices = FakeIndices(self.docs)

    def count(self, index):
        return {"count": len(self.docs[index])}


def fake_bulk(client, actions, max_retries=0):
    for a in actions:
        client.docs[a["_index"]].append(a)


class Embedder:
    def __init__(self):
        self.calls = 0

    def __call__(self, texts):
        self.calls += len(texts)
        return [[float(len(t) % 7 + 1)] * 4 for t in texts]


def make():
    emb = Embedder()
    return Stores(FakeIndex(), FakeOS(), "rtdp-docs", emb, os_bulk=fake_bulk), emb


@pytest.fixture
def corpus(monkeypatch):
    rows = [row("a.md", "A", "alpha text"), row("b.md", "B", "beta text")]
    monkeypatch.setattr(rb, "iter_corpus", lambda *a, **k: iter(rows))
    return rows


def test_chunk_ids_stable_and_dedupe_keeps_occurrences():
    rows = [row("a.md", "H", "same words here"), row("b.md", "H", "Same  words\nhere")]
    one, two = chunk_sections(rows), chunk_sections(rows)
    assert [c.id for c in one] == [c.id for c in two] and len(one) == 1
    c = one[0]
    assert c.text == "H\n\nsame words here" and c.occurrence_count == 2
    assert [o["path"] for o in c.occurrences] == ["a.md", "b.md"]


def test_pathological_input_bounded():
    chunks = chunk_sections([row("x.md", "H", "x" * 50_000)])
    assert len(chunks) > 1
    assert all(len(c.text) <= CHUNK_MAX_CHARS + len("H\n\n") for c in chunks)
    assert max(len(json.dumps(meta_metadata(c))) for c in chunks) < 40_000


def test_occurrences_capped():
    rows = [row(f"{i}.md", "H", "dup") for i in range(30)]
    (c,) = chunk_sections(rows)
    assert len(c.occurrences) == 20 and c.occurrence_count == 30


def test_version_deterministic_and_content_sensitive():
    a = chunk_sections([row("a.md", "A", "one"), row("b.md", "B", "two")])
    assert rb.version_of(a) == rb.version_of(list(reversed(a)))
    assert rb.version_of(a) != rb.version_of(chunk_sections([row("a.md", "A", "one")]))


def test_build_twice_is_noop_and_change_reembeds_only_changed(tmp_path, corpus):
    stores, emb = make()
    r1 = rb.build(stores, tmp_path, {}, tmp_path)
    assert (r1.built, r1.embedded, r1.cached, r1.chunks) == (True, 2, 0, 2)
    r2 = rb.build(stores, tmp_path, {}, tmp_path)
    assert (r2.built, r2.version, emb.calls) == (False, r1.version, 2)
    corpus[1] = row("b.md", "B", "beta changed")
    r3 = rb.build(stores, tmp_path, {}, tmp_path)
    assert (r3.built, r3.embedded, r3.cached) == (True, 1, 1) and r3.version != r1.version
    assert stores.read_meta()["versions"] == [r1.version, r3.version]
    assert stores.read_meta()["active"] is None  # build never promotes


def good_eval(tmp_path, version, hi=0.9, fts=0.6, bm25=0.7):
    p = tmp_path / "eval.json"
    m = {"point": 0.0, "ci95": [0, hi]}
    p.write_text(
        json.dumps(
            {
                "index_version": version,
                "methods": {
                    "fts5": {"recall@5": {"point": fts, "ci95": [0, 1]}},
                    "bm25": {"recall@5": {"point": bm25, "ci95": [0, 1]}},
                    "hybrid_rerank": {"recall@5": m},
                },
            }
        )
    )
    return p


def test_guard_refuses_and_accepts(tmp_path, corpus):
    stores, _ = make()
    v = rb.build(stores, tmp_path, {}, tmp_path).version
    with pytest.raises(rb.PromotionRefused, match="0.650.*0.600.*0.700"):
        rb.promote(stores, good_eval(tmp_path, v, hi=0.65))
    assert stores.read_meta()["active"] is None
    assert rb.promote(stores, good_eval(tmp_path, v)) == v
    assert stores.read_meta()["active"] == v


def test_promote_rollback_and_retention_keeps_two(tmp_path, corpus):
    stores, _ = make()
    versions = []
    for i in range(4):
        corpus[0] = row("a.md", "A", f"alpha {i}")
        versions.append(rb.build(stores, tmp_path, {}, tmp_path).version)
        rb.promote(stores, good_eval(tmp_path, versions[-1]))
    m = stores.read_meta()
    assert (m["active"], m["previous"], m["versions"]) == (versions[3], versions[2], versions[2:])
    assert set(stores.pine_counts()) == {"v" + v for v in versions[2:]} | {"_meta"}
    assert set(stores.os.docs) == {f"rtdp-docs-v{v}" for v in versions[2:]}
    assert rb.rollback(stores) == versions[2]
    assert stores.read_meta()["active"] == versions[2]
    assert rb.status(stores)["counts"][versions[3]] == {"pinecone": 2, "opensearch": 2}


def test_rollback_without_previous_errors(tmp_path, corpus):
    stores, _ = make()
    rb.build(stores, tmp_path, {}, tmp_path)
    with pytest.raises(rb.PromotionRefused, match="no previous"):
        rb.rollback(stores)


def test_credentials_never_in_error_text():
    url, auth = "https://admin:s3cret-pw@os.example:9200", "admin:s3cret-pw"
    with pytest.raises(StoreError) as e, guarded("index", "os.example"):
        raise ConnectionError(f"cannot reach {url} with {auth}")
    assert "s3cret" not in str(e.value) and "os.example" in str(e.value)
    assert e.value.__cause__ is None
    for linked in (e.value.__context__, e.value.__cause__):
        assert linked is None or "s3cret" not in str(linked)
    assert "s3cret" not in repr(e.value.__context__)


def test_upsert_batches_stay_under_pinecone_limit():
    worst = Chunk(
        "i" * 64,
        "x" * 2400,
        "project",
        "p" * 200,
        "u" * 200,
        "h" * 1000,
        "lic",
        occurrences=[
            {"source": "s", "path": "p" * 200, "heading_path": "h" * 300, "url": "u" * 200}
        ]
        * 20,
        occurrence_count=20,
    )
    recs = [
        {"id": f"{i}", "values": [0.123456789] * 1024, "metadata": meta_metadata(worst)}
        for i in range(300)
    ]
    batches = list(upsert_batches(recs))
    assert sum(len(b) for b in batches) == 300
    assert all(len(b) <= 100 and len(json.dumps(b)) < 2_000_000 for b in batches)


def test_heading_capped_in_text_and_metadata():
    (c,) = chunk_sections([row("a.md", "H" * 5000, "body")])
    assert len(c.text) < 400 and c.heading_path == "H" * 5000
    assert len(meta_metadata(c)["heading_path"]) == 1000


def test_empty_corpus_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(rb, "iter_corpus", lambda *a, **k: iter([]))
    stores, _ = make()
    with pytest.raises(rb.PromotionRefused, match="no chunks"):
        rb.build(stores, tmp_path, {}, tmp_path)
    assert stores.read_meta()["versions"] == []


def test_late_embed_failure_keeps_earlier_batches(tmp_path, monkeypatch):
    rows = [row(f"{i}.md", f"H{i}", f"text {i}") for i in range(96 * 3 + 5)]
    monkeypatch.setattr(rb, "iter_corpus", lambda *a, **k: iter(rows))
    stores, emb = make()
    inner, state = stores.embed, {"n": 0, "fail": True}

    def flaky(texts):
        state["n"] += 1
        if state["fail"] and state["n"] == 3:
            raise ConnectionError("boom")
        return inner(texts)

    stores.embed = flaky
    with pytest.raises(StoreError):
        rb.build(stores, tmp_path, {}, tmp_path)
    state["fail"] = False
    emb.calls = 0
    r = rb.build(stores, tmp_path, {}, tmp_path)
    assert (r.embedded, r.cached) == (101, 192)
    assert emb.calls == 101


def test_retention_uses_fresh_meta_not_stale_read(tmp_path, corpus):
    stores, _ = make()
    vs = []
    for i in range(3):
        corpus[0] = row("a.md", "A", f"alpha {i}")
        vs.append(rb.build(stores, tmp_path, {}, tmp_path).version)
    stale = stores.read_meta()  # active None
    stores.read_meta = lambda: dict(stale)  # fetch keeps returning stale meta after promote
    rb.promote(stores, good_eval(tmp_path, vs[0]), vs[0])
    assert vs[0] in {k[1:] for k in stores.pine_counts()}
    assert f"rtdp-docs-v{vs[0]}" in stores.os.docs


def test_retention_failure_reports_promoted(tmp_path, corpus, capsys, monkeypatch):
    stores, _ = make()
    v = rb.build(stores, tmp_path, {}, tmp_path).version

    def boom(m):
        raise ConnectionError("https://u:s3cret@host")

    monkeypatch.setattr(stores, "drop_old", boom)
    with pytest.raises(rb.RetentionFailed) as e:
        rb.promote(stores, good_eval(tmp_path, v))
    assert str(e.value).startswith(f"promoted {v}; retention failed") and "s3cret" not in str(
        e.value
    )
    assert stores.read_meta()["active"] == v


def test_promote_missing_eval_is_clear(tmp_path, corpus):
    stores, _ = make()
    rb.build(stores, tmp_path, {}, tmp_path)
    with pytest.raises(rb.PromotionRefused, match="unreadable eval"):
        rb.promote(stores, tmp_path / "nope.json")


def test_noop_build_registers_missing_version(tmp_path, corpus):
    stores, _ = make()
    v = rb.build(stores, tmp_path, {}, tmp_path).version
    stores.write_meta(None, None, [])
    r = rb.build(stores, tmp_path, {}, tmp_path)
    assert not r.built and stores.read_meta()["versions"] == [v]


def test_make_stores_only_build_creates_index_and_embedder(monkeypatch):
    import pinecone
    from pydantic import SecretStr

    from rtdp.rag.store import make_stores

    log = []

    class FakePC:
        def __init__(self, api_key):
            pass

        def list_indexes(self):
            return SimpleNamespace(names=lambda: [])

        def create_index(self, **kw):
            log.append("create")

        def Index(self, name):  # noqa: N802
            return FakeIndex()

    class FakeEmb:
        def __init__(self, client):
            log.append("embeddings")
            self.embed_documents = lambda t: []

    monkeypatch.setattr(pinecone, "Pinecone", FakePC)
    monkeypatch.setattr("rtdp.rag.store.PineconeInferenceEmbeddings", FakeEmb)
    s = SimpleNamespace(
        docs_pinecone_api_key=SecretStr("k"),
        docs_opensearch_url="http://localhost:9200",
        docs_opensearch_auth=None,
        docs_index_prefix="rtdp-docs",
    )
    with pytest.raises(StoreError, match="does not exist"):
        make_stores(s)
    assert log == []
    make_stores(s, build=True)
    assert log == ["create", "embeddings"]


def test_promote_refuses_eval_of_another_version(tmp_path, corpus):
    stores, _ = make()
    v = rb.build(stores, tmp_path, {}, tmp_path).version
    with pytest.raises(rb.PromotionRefused, match="eval scored version 'old'"):
        rb.promote(stores, good_eval(tmp_path, "old"), v)
    with pytest.raises(rb.PromotionRefused, match="unknown version 'old'"):
        rb.promote(stores, good_eval(tmp_path, "old"))
    assert stores.read_meta()["active"] is None
    assert rb.promote(stores, good_eval(tmp_path, v)) == v  # default: the version the eval scored


def test_stack_chunks_carry_source_group_in_both_stores():
    (c,) = chunk_sections([row("d.md", "H", "duckdb text", source="stack/duckdb")])
    assert c.source == "stack/duckdb" and c.source_group == "stack"
    assert meta_metadata(c)["source_group"] == "stack"
    assert os_doc(c, "ix")["source_group"] == "stack"
    assert INDEX_BODY["mappings"]["properties"]["source_group"] == {"type": "keyword"}


def test_version_changes_with_url_or_licence():
    base = row("a.md", "A", "one")
    other_url = ("project", "a.md", "u/other", "lic", Section("A", "one"))
    other_lic = ("project", "a.md", "u/a.md", "MIT", Section("A", "one"))
    v = rb.version_of(chunk_sections([base]))
    assert v != rb.version_of(chunk_sections([other_url]))
    assert v != rb.version_of(chunk_sections([other_lic]))


class LaggyIndex(FakeIndex):
    """Namespace counts lag behind the upserts for `lag` stats calls."""

    def __init__(self, lag):
        super().__init__()
        self.lag = lag

    def describe_index_stats(self):
        if self.lag > 0:
            self.lag -= 1
            return SimpleNamespace(namespaces={})
        return super().describe_index_stats()


def test_build_waits_for_pinecone_visibility_before_writing_meta(tmp_path, corpus, monkeypatch):
    stores = Stores(LaggyIndex(2), FakeOS(), "rtdp-docs", Embedder(), os_bulk=fake_bulk)
    monkeypatch.setattr(rb.time, "sleep", lambda s: None)
    r = rb.build(stores, tmp_path, {}, tmp_path)
    assert stores.read_meta()["versions"] == [r.version]


def test_build_fails_without_meta_when_never_visible(tmp_path, corpus, monkeypatch):
    stores = Stores(LaggyIndex(10**9), FakeOS(), "rtdp-docs", Embedder(), os_bulk=fake_bulk)
    ticks = iter(range(0, 10**6, 50))
    monkeypatch.setattr(rb.time, "sleep", lambda s: None)
    monkeypatch.setattr(rb.time, "monotonic", lambda: next(ticks))
    with pytest.raises(StoreError, match="did not reach 2 vectors"):
        rb.build(stores, tmp_path, {}, tmp_path)
    assert stores.read_meta()["versions"] == []


def test_inference_embeddings_real_client_offline_and_no_langchain_embeddings():
    import pathlib

    pinecone = pytest.importorskip("pinecone")
    from rtdp.rag.store import PineconeInferenceEmbeddings

    PineconeInferenceEmbeddings(pinecone.Pinecone(api_key="dummy"))  # the old class raised here
    root = pathlib.Path(__file__).resolve().parents[1]
    for d in ("src/rtdp/rag", "scripts"):
        for f in (root / d).rglob("*.py"):
            assert "PineconeEmbeddings" not in f.read_text(encoding="utf-8"), f


def test_inference_embeddings_batches_and_input_types():
    from rtdp.rag.store import EMBED_BATCH, PineconeInferenceEmbeddings

    calls = []

    class Inf:
        def embed(self, model, inputs, parameters):
            calls.append((len(inputs), parameters["input_type"]))
            items = [
                {"values": [1.0]} if i % 2 else SimpleNamespace(values=[2.0])
                for i in range(len(inputs))
            ]
            return SimpleNamespace(data=items)

    e = PineconeInferenceEmbeddings(SimpleNamespace(inference=Inf()))
    out = e.embed_documents(["t"] * (EMBED_BATCH + 4))
    assert calls == [(EMBED_BATCH, "passage"), (4, "passage")]
    assert len(out) == EMBED_BATCH + 4 and out[0] == [2.0] and out[1] == [1.0]
    assert e.embed_query("q") == [2.0] and calls[-1] == (1, "query")


class _HTTPError(Exception):
    def __init__(self, status):
        self.status = status


def _flaky_stores(fails, status):
    calls = []

    def embed(batch):
        calls.append(len(batch))
        if len(calls) <= fails:
            raise _HTTPError(status)
        return [[0.0]] * len(batch)

    return Stores(FakeIndex(), FakeOS(), "rtdp-docs", embed, os_bulk=fake_bulk), calls


def test_embed_retries_rate_limit_then_succeeds(monkeypatch):
    slept = []
    monkeypatch.setattr(store_mod.time, "sleep", slept.append)
    stores, calls = _flaky_stores(2, 429)
    assert stores.embed_texts(["a", "b"]) == [[0.0], [0.0]]
    assert len(calls) == 3 and slept == [store_mod.EMBED_RETRY_S] * 2


def test_embed_retries_are_bounded_and_report_status(monkeypatch):
    monkeypatch.setattr(store_mod.time, "sleep", lambda s: None)
    stores, calls = _flaky_stores(10**6, 429)
    with pytest.raises(StoreError, match=r"embed failed against pinecone: _HTTPError \(HTTP 429\)"):
        stores.embed_texts(["a"])
    assert len(calls) == store_mod.EMBED_RETRIES


def test_embed_does_not_retry_other_errors(monkeypatch):
    monkeypatch.setattr(store_mod.time, "sleep", lambda s: pytest.fail("slept"))
    stores, calls = _flaky_stores(1, 400)
    with pytest.raises(StoreError, match=r"\(HTTP 400\)"):
        stores.embed_texts(["a"])
    assert len(calls) == 1
