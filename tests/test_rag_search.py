"""Hybrid retrieval with fakes: fusion, fallbacks, envelope, filters, span (no network)."""

from types import SimpleNamespace

import pytest

pytest.importorskip("langchain_classic")
pytest.importorskip("langchain_pinecone")
pytest.importorskip("opensearchpy")

from langchain_core.embeddings import Embeddings  # noqa: E402
from pydantic import SecretStr  # noqa: E402

from rtdp import telemetry  # noqa: E402
from rtdp.config import Settings  # noqa: E402
from rtdp.rag import search as rs  # noqa: E402

SECRET = "pcsk-SECRET-KEY"
OSAUTH = "admin:HUNTER2"


def meta(cid, path=None, heading="H", source="project"):
    path = path or f"{cid}.md"
    return {
        "source": source, "path": path, "url": f"u/{path}", "heading_path": heading,
        "licence": "MIT", "text": f"text {cid}",
    }  # fmt: skip


class FakeEmb(Embeddings):
    def embed_documents(self, texts):
        return [[0.0] for _ in texts]

    def embed_query(self, text):
        return [0.1]


class FakeIndex:
    def __init__(self, ids, fail=False, active="7"):
        self.ids, self.fail, self.active, self.queries = ids, fail, active, []
        self.metas = {i: meta(i) for i in ids}
        self.config = SimpleNamespace(host="h", api_key="k")

    def fetch(self, ids, namespace, **kw):
        self.fetch_kw = kw
        if self.fail:
            raise RuntimeError(f"boom {SECRET}")
        if namespace == "_meta":
            md = {"active": self.active, "previous": "", "versions": [self.active]}
            return SimpleNamespace(vectors={"active": SimpleNamespace(metadata=md)})
        return SimpleNamespace(
            vectors={i: SimpleNamespace(metadata=self.metas[i]) for i in ids if i in self.metas}
        )

    def query(self, **kw):
        if self.fail:
            raise RuntimeError(f"boom {SECRET}")
        self.queries.append(kw)
        return {
            "matches": [{"id": i, "score": 1.0, "metadata": dict(self.metas[i])} for i in self.ids]
        }


class FakeOS:
    def __init__(self, ids, fail=False):
        self.ids, self.fail, self.calls = ids, fail, []

    def search(self, index, body, request_timeout):
        if self.fail:
            raise RuntimeError(f"boom {OSAUTH}")
        self.calls.append((index, body, request_timeout))
        hits = []
        for i in self.ids:
            m = meta(i)
            src = {k: m[k] for k in ("source", "path", "url", "heading_path", "text")}
            hits.append({"_id": i, "_source": {**src, "chunk_id": i}})
        return {"hits": {"hits": hits}}


class Err(Exception):
    def __init__(self, status):
        self.status = status


class FakeInfer:
    def __init__(self, err=None, order=None):
        self.err, self.order, self.calls = err, order, []

    def rerank(self, **kw):
        self.calls.append(kw)
        if self.err:
            raise self.err
        docs = kw["documents"]
        idx = self.order or list(range(len(docs)))[::-1]  # default: reverse the fused order
        return SimpleNamespace(data=[{"index": i} for i in idx[: kw["top_n"]]])


@pytest.fixture
def wire(monkeypatch):
    def _wire(dense, bm25=None, infer=None, os_fail=False, idx_fail=False, tweak=None):
        index = FakeIndex(dense, fail=idx_fail)
        if tweak:
            tweak(index)
        conn = {
            "index": index, "embed": FakeEmb(), "infer": infer or FakeInfer(),
            "prefix": "rtdp-docs",
            "os": None if bm25 is None else FakeOS(bm25, fail=os_fail),
        }  # fmt: skip
        monkeypatch.setattr(rs, "_connect", lambda settings: conn)
        return conn

    return _wire


S = Settings()


def test_fusion_dedupes_chunk_in_both_legs(wire):
    # rerank is identity here so the order shown is the RRF order: b is in both legs -> first
    c = wire(["a", "b", "c"], bm25=["b", "d"], infer=FakeInfer(order=[0, 1, 2, 3]))
    out = rs.search(S, "q", limit=10)
    paths = [d["text"] for d in out["untrusted_documents"]["documents"]]
    assert paths == ["text b", "text a", "text d", "text c"]  # b once; ties: dense first
    assert out["retrieval"] == "hybrid_rerank" and out["index_version"] == "7"
    docs = c["infer"].calls[0]["documents"]
    assert [d["id"] for d in docs] == ["b", "a", "d", "c"]
    assert c["infer"].calls[0]["parameters"] == {"truncate": "END"}
    assert c["infer"].calls[0]["model"] == rs.RERANK_MODEL


def test_envelope_and_clamps(wire):
    wire(["a"], bm25=["a"])
    out = rs.search(S, "x" * 900, limit=99)
    assert len(out["query"]) == 500
    env = out["untrusted_documents"]
    assert env["note"].startswith("Retrieved documentation text.")
    assert set(env["documents"][0]) == {
        "source", "path", "url", "heading_path", "licence", "text"
    }  # fmt: skip
    assert out["source_filter"] is None
    with pytest.raises(ValueError):
        rs.search(S, "q", source="other")


def test_source_filter_both_legs(wire):
    c = wire(["a"], bm25=["a"])
    out = rs.search(S, "q", source="aim")
    assert c["index"].queries[0]["filter"] == {"source_group": {"$eq": "aim"}}
    assert c["index"].queries[0]["namespace"] == "v7" and c["index"].queries[0]["top_k"] == 50
    idx, body, timeout = c["os"].calls[0]
    assert body["query"]["bool"]["filter"] == [{"term": {"source_group": "aim"}}]
    assert body["size"] == 50 and idx == "rtdp-docs-v7" and timeout == rs.OS_TIMEOUT
    assert out["source_filter"] == "aim"


def test_no_opensearch_is_dense_rerank(wire):
    wire(["a", "b"])
    assert rs.search(S, "q")["retrieval"] == "dense_rerank"


def test_opensearch_error_is_dense_rerank_and_scrubbed(wire):
    wire(["a", "b"], bm25=["a"], os_fail=True)
    out = rs.search(S, "q")
    assert out["retrieval"] == "dense_rerank"
    assert len(out["untrusted_documents"]["documents"]) == 2


def test_rerank_429_is_hybrid_quota(wire):
    wire(["a", "b"], bm25=["b"], infer=FakeInfer(err=Err(429)))
    out = rs.search(S, "q")
    assert out["retrieval"] == "hybrid"
    assert out["untrusted_documents"]["documents"][0]["text"] == "text b"  # fused order kept


def test_rerank_other_error_is_hybrid_error(wire):
    wire(["a", "b"], bm25=["b"], infer=FakeInfer(err=Err(400)))
    assert rs.search(S, "q")["retrieval"] == "hybrid"
    wire(["a"], bm25=["b"], infer=FakeInfer(err=TimeoutError("t")))
    assert rs.search(S, "q")["retrieval"] == "hybrid"


def test_compressor_raises_typed_errors_not_swallowed():
    from langchain_core.documents import Document

    docs = [Document(page_content="t", metadata={"chunk_id": "a"})]
    comp = rs._lc()["Compressor"]
    with pytest.raises(rs.RerankQuota):
        comp(infer=FakeInfer(err=Err(429)), top_n=1).compress_documents(docs, "q")
    with pytest.raises(rs.RerankError) as e:
        comp(infer=FakeInfer(err=Err(400)), top_n=1).compress_documents(docs, "q")
    assert not isinstance(e.value, rs.RerankQuota)


def test_bm25_retriever_passes_source_filter_and_size():
    os_ = FakeOS(["a"])
    r = rs._lc()["BM25"](client=os_, index="ix", source="stack", k=50)
    [d] = r.invoke("the query")
    idx, body, timeout = os_.calls[0]
    assert (idx, body["size"], timeout) == ("ix", 50, rs.OS_TIMEOUT)
    assert body["query"]["bool"]["filter"] == [{"term": {"source_group": "stack"}}]
    assert body["query"]["bool"]["must"] == [{"match": {"text": "the query"}}]
    assert d.metadata["chunk_id"] == "a" and d.page_content == "text a"


def test_slow_rerank_and_slow_bm25_degrade(wire, monkeypatch):
    import time

    monkeypatch.setattr(rs, "PINE_TIMEOUT", 0.2)
    monkeypatch.setattr(rs, "OS_TIMEOUT", 0.2)

    class Slow(FakeInfer):
        def rerank(self, **kw):
            time.sleep(1)

    wire(["a", "b"], bm25=["b"], infer=Slow())
    t = time.perf_counter()
    assert rs.search(S, "q")["retrieval"] == "hybrid"  # rerank timed out -> skipped
    assert time.perf_counter() - t < 0.9

    c = wire(["a"], bm25=["b"])
    c["os"].search = lambda **kw: time.sleep(1)
    t = time.perf_counter()
    assert rs.search(S, "q")["retrieval"] == "dense_rerank"  # BM25 timed out -> dense only
    assert time.perf_counter() - t < 0.9


def test_whole_search_bounded_by_deadline(wire, monkeypatch):
    import time

    monkeypatch.setattr(rs, "SEARCH_DEADLINE_S", 0.5)

    class Slow(FakeInfer):
        def rerank(self, **kw):
            time.sleep(2)

    c = wire(["a", "b"], bm25=["b"], infer=Slow())
    real = c["index"].fetch

    def fetch(ids, namespace, **kw):
        if namespace != "_meta":
            time.sleep(2)
        return real(ids, namespace, **kw)

    c["index"].fetch = fetch
    t = time.perf_counter()
    out = rs.search(S, "q")
    assert time.perf_counter() - t < 1.2
    assert out["retrieval"] == "hybrid"  # rerank cut by the deadline


def test_slow_dense_is_unavailable(wire, monkeypatch):
    import time

    monkeypatch.setattr(rs, "PINE_TIMEOUT", 0.2)
    monkeypatch.setattr(rs, "_dense", lambda *a: time.sleep(1))
    wire(["a"])
    with pytest.raises(rs.RagUnavailable) as e:
        rs.search(S, "q")
    assert e.value.code == "timeout"


def test_opensearch_and_rerank_fail(wire):
    wire(["a", "b"], bm25=["a"], os_fail=True, infer=FakeInfer(err=Err(429)))
    out = rs.search(S, "q")
    assert out["retrieval"] == "dense_rerank"
    assert [d["text"] for d in out["untrusted_documents"]["documents"]] == ["text a", "text b"]


def test_dense_failure_and_no_version_raise_unavailable(wire):
    wire(["a"], bm25=["a"], idx_fail=True)
    with pytest.raises(rs.RagUnavailable) as e:
        rs.search(S, "q")
    assert SECRET not in str(e.value) and e.value.__cause__ is None
    assert e.value.__context__ is None or SECRET not in repr(e.value.__context__)
    wire(["a"], tweak=lambda i: setattr(i, "active", ""))
    with pytest.raises(rs.RagUnavailable, match="no active"):
        rs.search(S, "q")

    def fail_query(i):
        i.query = lambda **kw: (_ for _ in ()).throw(RuntimeError(SECRET))

    wire(["a"], tweak=fail_query)
    with pytest.raises(rs.RagUnavailable) as e:
        rs.search(S, "q")
    assert SECRET not in str(e.value) and "Pinecone query failed" in str(e.value)
    assert e.value.__cause__ is None and SECRET not in repr(e.value.__context__)


def test_no_key_is_unavailable():
    with pytest.raises(rs.RagUnavailable, match="no Pinecone API key"):
        rs.search(Settings(docs_pinecone_api_key=None), "q")


def test_connect_builds_clients_once_without_network(monkeypatch):
    import langchain_pinecone
    import pinecone

    class FakePC:  # the real ones call the Pinecone API on construction / Index()
        def __init__(self, api_key):
            self.inference = object()

        def Index(self, name):  # noqa: N802
            return name

    monkeypatch.setattr(pinecone, "Pinecone", FakePC)
    monkeypatch.setattr(langchain_pinecone, "PineconeEmbeddings", lambda **kw: FakeEmb())
    rs._CACHE.clear()
    s = Settings(docs_pinecone_api_key=SecretStr(SECRET))
    conn = rs._connect(s)
    assert conn["os"] is None and rs._connect(s) is conn  # cached
    rs._CACHE.clear()
    s = Settings(
        docs_pinecone_api_key=SecretStr(SECRET),
        docs_opensearch_url="https://os.example:443",
        docs_opensearch_auth=SecretStr(OSAUTH),
    )
    assert rs._connect(s)["os"] is not None
    rs._CACHE.clear()


def test_window_collapse_one_section(wire):
    def tweak(i):
        i.metas["w1"] = meta("w1", path="p.md", heading="S")
        i.metas["w2"] = meta("w2", path="p.md", heading="S")

    wire(["w1", "x", "w2"], infer=FakeInfer(order=[0, 1, 2]), tweak=tweak)
    docs = rs.search(S, "q")["untrusted_documents"]["documents"]
    assert len(docs) == 2
    assert docs[0]["text"] == "text w1\n\ntext w2" and docs[1]["text"] == "text x"


def test_licence_filled_for_opensearch_only_hits(wire):
    wire(
        ["a"],
        bm25=["z"],
        infer=FakeInfer(order=[1, 0]),
        tweak=lambda i: i.metas.update(z=meta("z")),
    )
    docs = rs.search(S, "q")["untrusted_documents"]["documents"]
    assert {d["licence"] for d in docs} == {"MIT"}


def test_credentials_absent_from_everything(wire):
    wire(["a"], bm25=["a"], os_fail=True, infer=FakeInfer(err=Err(400)))
    out = rs.search(S, "q")
    assert OSAUTH not in repr(out) and SECRET not in repr(out)


def _fail_import(monkeypatch, name, culprit):
    import builtins

    real = builtins.__import__

    def fake(n, *a, **k):
        if n == name:
            raise ImportError("x", name=culprit)
        return real(n, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)


def test_import_guard_masks_only_rag_modules(monkeypatch):
    _fail_import(monkeypatch, "langchain_pinecone", "langchain_pinecone")
    with pytest.raises(rs.RagUnavailable, match="extra is not installed"):
        rs._imports()
    _fail_import(monkeypatch, "langchain_pinecone", "something_else")
    with pytest.raises(ImportError) as e:
        rs._imports()
    assert not isinstance(e.value, rs.RagUnavailable)


otel = pytest.importorskip("opentelemetry.sdk.trace", reason="needs the [otel] extra")


@pytest.fixture
def spans(monkeypatch):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exp = InMemorySpanExporter()
    prov = TracerProvider()
    prov.add_span_processor(SimpleSpanProcessor(exp))
    monkeypatch.setattr(telemetry, "_tracing_ready", True)
    monkeypatch.setattr("opentelemetry.trace.get_tracer", lambda *a, **k: prov.get_tracer("t"))
    return lambda: dict(exp.get_finished_spans()[-1].attributes)


def test_span_attributes_without_query_text(wire, spans):
    wire(["a", "b"], bm25=["b"], infer=FakeInfer(err=Err(429)))
    rs.search(S, "SECRET-QUERY-TEXT", source="stack")
    a = spans()
    assert a["rtdp.retrieval.mode"] == "hybrid"
    assert a["rtdp.retrieval.index_version"] == "7"
    assert a["rtdp.retrieval.source_filter"] == "stack"
    assert a["rtdp.retrieval.candidates.dense"] == 2 and a["rtdp.retrieval.candidates.bm25"] == 1
    assert a["rtdp.retrieval.candidates.fused"] == 2
    assert a["rtdp.retrieval.rerank_skipped"] == "quota"
    for k in ("dense", "bm25", "rerank", "total"):
        assert f"rtdp.retrieval.ms.{k}" in a
    assert "SECRET-QUERY-TEXT" not in repr(a)


@pytest.mark.parametrize(
    ("err", "reason"),
    [(Err(429), "quota"), (Err(400), "error"), (TimeoutError("t"), "error")],
)
def test_rerank_skipped_reason_on_span_and_mode(wire, spans, err, reason):
    wire(["a", "b"], bm25=["b"], infer=FakeInfer(err=err))
    assert rs.search(S, "q")["retrieval"] == "hybrid"
    assert spans()["rtdp.retrieval.rerank_skipped"] == reason


def test_unavailable_span_is_lexical_with_reason_code(wire, spans):
    wire(["a"], idx_fail=True)
    with pytest.raises(rs.RagUnavailable):
        rs.search(S, "SECRET-QUERY-TEXT")
    a = spans()
    assert a["rtdp.retrieval.mode"] == "lexical"
    assert a["rtdp.retrieval.unavailable_reason"] == "meta"
    assert SECRET not in repr(a) and "SECRET-QUERY-TEXT" not in repr(a)


def test_pool_tasks_run_in_the_callers_context(monkeypatch):
    import contextvars
    from concurrent.futures import ThreadPoolExecutor

    var = contextvars.ContextVar("v", default="unset")
    var.set("caller")
    pool = ThreadPoolExecutor(1)
    try:
        assert rs._submit(pool, var.get).result() == "caller"
        assert rs._submit(pool, var.get).result() == "caller"  # a fresh copy per task
    finally:
        pool.shutdown()


def test_tracing_off_in_caller_stays_off_in_pool_thread(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from langsmith import tracing_context
    from langsmith.utils import tracing_is_enabled

    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    pool = ThreadPoolExecutor(1)
    try:
        with tracing_context(enabled=False):
            assert rs._submit(pool, tracing_is_enabled).result() is False
    finally:
        pool.shutdown()
