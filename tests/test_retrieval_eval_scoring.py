"""Retrieval eval, ANN bench and reproduce rows on toy data (no network; LangSmith faked)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ev = _load("retrieval_eval")
bench = _load("retrieval_bench")
repro = _load("reproduce")

G = {"source": "project", "path": "a.md", "heading_path": "H"}


def md(path="a.md", heading="H", source="project", occ=None, cid=None):
    return {
        "chunk_id": cid or path,
        "source": source,
        "path": path,
        "heading_path": heading,
        "occurrences": occ or [],
    }


def questions():
    return [
        {"id": "q1", "question": "one", "source": "project", "tag": "paraphrase", "gold": [G]},
        {
            "id": "q2",
            "question": "two",
            "source": "aim",
            "tag": "identifier",
            "gold": [{"source": "aim", "path": "b.md", "heading_path": "X"}],
        },
        {"id": "q3", "question": "three", "source": "stack", "tag": "unanswerable", "gold": []},
    ]


def write_questions(tmp_path):
    p = tmp_path / "q.json"
    p.write_text(json.dumps({"version": 1, "questions": questions()}), encoding="utf-8")
    return p


# ------------------------------------------------------------------ relevance and scoring
def test_relevance_by_triple_and_by_occurrence():
    assert ev.is_relevant(md(), [G])
    assert not ev.is_relevant(md("z.md"), [G])
    assert not ev.is_relevant(md(heading="other"), [G])
    dup = md("z.md", occ=[{"source": "project", "path": "a.md", "heading_path": "H"}])
    assert ev.is_relevant(dup, [G])
    as_json = md("z.md", occ=None) | {"occurrences": json.dumps(dup["occurrences"])}
    assert ev.is_relevant(as_json, [G])  # Pinecone stores occurrences as a JSON string


def test_recall_and_mrr_on_ranked_lists():
    s = ev.question_scores([False, False, True, False])
    assert s == {"recall@1": 0.0, "recall@5": 1.0, "mrr": pytest.approx(1 / 3)}
    assert ev.question_scores([True])["mrr"] == 1.0
    miss = ev.question_scores([False] * 10)
    assert miss == {"recall@1": 0.0, "recall@5": 0.0, "mrr": 0.0}
    late = ev.question_scores([False] * 6 + [True])  # rank 7: not in recall@5, still in MRR
    assert late["recall@5"] == 0.0 and late["mrr"] == pytest.approx(1 / 7)


def results(hits_by_q):
    return {q: {"hits": h, "timings": {"search": 2.0}} for q, h in hits_by_q.items()}


def test_summarise_excludes_unanswerable_and_splits():
    qs = questions()
    res = results(
        {
            "q1": [(md(), 3.0)],
            "q2": [(md("zz.md"), 2.0)],
            "q3": [(md("zz.md"), 0.5), (md(), 0.1)],
        }
    )
    out = ev.summarise(qs, res, resamples=200)
    assert out["recall@1"]["point"] == 0.5  # 2 answerable questions only
    assert out["by_source"]["project"]["recall@5"]["point"] == 1.0
    assert out["by_source"]["aim"]["recall@5"]["point"] == 0.0
    assert set(out["by_tag"]) == {"paraphrase", "identifier"}  # unanswerable is not a recall tag
    assert "stack" not in out["by_source"]
    assert out["unanswerable_top1_score"] == {
        "n": 1,
        "min": 0.5,
        "p50": 0.5,
        "p95": 0.5,
        "max": 0.5,
    }
    assert out["latency_ms"]["search"] == {"p50": 2.0, "p95": 2.0}
    assert out["latency_ms"]["total"]["p50"] == 2.0


def test_bootstrap_is_deterministic_and_bounded():
    x = [1, 0, 1, 1, 0, 1, 0, 1, 1, 1]
    a, b = ev.bootstrap_ci(x, resamples=500), ev.bootstrap_ci(x, resamples=500)
    assert a == b and a["point"] == 0.7
    lo, hi = a["ci95"]
    assert 0 <= lo <= 0.7 <= hi <= 1
    assert ev.bootstrap_ci([1, 1, 1], resamples=100) == {"point": 1.0, "ci95": [1.0, 1.0]}
    assert ev.bootstrap_ci([x for x in []]) == {"point": None, "ci95": [None, None]}


def test_questions_schema_and_sha(tmp_path):
    p = write_questions(tmp_path)
    qs, sha = ev.load_questions(p)
    assert len(qs) == 3 and len(sha) == 64
    bad = json.loads(p.read_text())
    bad["questions"][2]["gold"] = [G]  # unanswerable must have no gold
    p.write_text(json.dumps(bad))
    with pytest.raises(ValueError):
        ev.load_questions(p)


# ------------------------------------------------------------------ runners and output
def fake_runner(by_question):
    def run(question, source=None):
        return by_question[question], {"search": 1.0}

    return run


RUNNERS = {
    name: fake_runner({"one": [(md(), 1.0)], "two": [(md("b.md", "X", "aim"), 1.0)], "three": []})
    for name in ("fts5", "bm25", "hybrid_rerank")
}


def run_main(tmp_path, *extra, **kw):
    out = tmp_path / "out.json"
    args = ["--questions", str(write_questions(tmp_path)), "--out", str(out), *extra]
    code = ev.main(args, settings=kw.pop("settings", None) or make_settings(), **kw)
    return code, out


def make_settings(key=None):
    from rtdp.config import Settings

    s = Settings()
    return s.model_copy(update={"langsmith_api_key": key})


def test_json_shape_and_promotion_guard(tmp_path):
    pytest.importorskip("langchain_text_splitters")  # rtdp.rag.build imports the chunker
    from rtdp.rag.build import guard

    code, out = run_main(tmp_path, runners=RUNNERS)
    assert code == 0
    doc = json.loads(out.read_text())
    assert set(doc) >= {
        "generated_at", "commit", "index_version", "questions_sha256", "n_questions",
        "n_answerable", "seed", "resamples", "methods", "langsmith",
    }  # fmt: skip
    assert doc["n_questions"] == 3 and doc["n_answerable"] == 2
    assert doc["seed"] == 20261206 and doc["resamples"] == 10000
    m = doc["methods"]["fts5"]
    assert set(m) == {
        "recall@1", "recall@5", "mrr", "by_source", "by_tag", "unanswerable_top1_score",
        "latency_ms",
    }  # fmt: skip
    assert set(m["recall@5"]) == {"point", "ci95"} and len(m["recall@5"]["ci95"]) == 2
    assert doc["langsmith"] == {
        "dataset": None,
        "experiments": {k: None for k in RUNNERS},
    }
    ok, hi, fts, bm25 = guard(doc)
    assert ok and hi == fts == bm25 == 1.0


class FakeLS:
    def __init__(self, fail_eval=False, existing=False):
        self.fail_eval, self.existing = fail_eval, existing
        self.created, self.examples, self.experiments, self.scores = [], None, [], []

    def has_dataset(self, *, dataset_name):
        return self.existing

    def create_dataset(self, name, **kw):
        self.created.append(name)

    def create_examples(self, **kw):
        self.examples = kw

    def evaluate(self, target, *, data, evaluators, experiment_prefix, **kw):
        if self.fail_eval:
            raise RuntimeError("langsmith down")
        for inp, ref in zip(self.examples["inputs"], self.examples["outputs"], strict=True):
            out = target(inp)
            self.scores.append([e(out, ref) for e in evaluators])
        self.experiments.append(experiment_prefix)
        return SimpleNamespace(url=f"https://ls.example/{experiment_prefix}")


def test_upload_creates_dataset_and_records_urls(tmp_path):
    from pydantic import SecretStr

    ls = FakeLS()
    code, out = run_main(
        tmp_path, "--upload", runners=RUNNERS, client=ls, settings=make_settings(SecretStr("k"))
    )
    assert code == 0
    doc = json.loads(out.read_text())
    sha = doc["questions_sha256"]
    assert doc["langsmith"]["dataset"] == f"rtdp-retrieval-eval-{sha[:8]}"
    assert doc["langsmith"]["experiments"]["bm25"] == "https://ls.example/rtdp-retrieval-bm25"
    assert len(ls.created) == 1 and len(ls.examples["inputs"]) == 3
    first = ls.scores[0]  # q1 (answerable, hit at rank 1): all three evaluators score 1
    assert [r["score"] for r in first] == [1.0, 1.0, 1.0]
    assert [r["score"] for r in ls.scores[2]] == [None, None, None]  # unanswerable


def test_upload_reuses_existing_dataset(tmp_path):
    from pydantic import SecretStr

    ls = FakeLS(existing=True)
    run_main(
        tmp_path, "--upload", runners=RUNNERS, client=ls, settings=make_settings(SecretStr("k"))
    )
    assert ls.created == [] and ls.examples is None


def test_json_written_when_langsmith_fails(tmp_path):
    from pydantic import SecretStr

    ls = FakeLS(fail_eval=True)
    code, out = run_main(
        tmp_path, "--upload", runners=RUNNERS, client=ls, settings=make_settings(SecretStr("k"))
    )
    doc = json.loads(out.read_text())
    assert code == 0 and doc["methods"]["fts5"]["recall@5"]["point"] == 1.0
    assert doc["langsmith"]["dataset"] is not None
    assert doc["langsmith"]["experiments"]["fts5"] is None


def test_upload_without_key_exits_2_and_writes_nothing(tmp_path):
    code, out = run_main(tmp_path, "--upload", runners=RUNNERS)
    assert code == 2 and not out.exists()


def test_bad_methods_flag(tmp_path):
    code, _ = run_main(tmp_path, "--methods", "fts5,magic", runners=RUNNERS)
    assert code == 2


def test_fts5_runner_ranks_over_chunks():
    chunk = lambda i, t, s="project": SimpleNamespace(  # noqa: E731
        id=i, text=t, source=s, path=f"{i}.md", heading_path="H", occurrences=[]
    )
    run = ev.fts5_runner(
        [chunk("a", "iceberg snapshot time travel"), chunk("b", "radio contact airspace", "aim")]
    )
    hits, t = run("How does time travel work? NEAR AND", None)
    assert hits[0][0]["chunk_id"] == "a" and hits[0][1] > 0 and "search" in t
    assert [h[0]["chunk_id"] for h in run("airspace radio", "aim")[0]] == ["b"]
    assert run("???", None)[0] == []


# ------------------------------------------------------------------ dense / hybrid runners (fakes)
def test_pinecone_runners_with_fakes(monkeypatch):
    pytest.importorskip("langchain_classic")
    pytest.importorskip("langchain_pinecone")
    pytest.importorskip("opensearchpy")
    from rtdp.rag import search as rs
    from tests.test_rag_search import FakeEmb, FakeIndex, FakeOS

    class Infer:
        def rerank(self, **kw):
            n = len(kw["documents"])
            idx = list(range(n))[::-1][: kw["top_n"]]
            return SimpleNamespace(
                data=[{"index": i, "score": 0.9 - 0.1 * k} for k, i in enumerate(idx)]
            )

    conn = {
        "index": FakeIndex(["a", "b", "c"]), "embed": FakeEmb(), "infer": Infer(),
        "prefix": "rtdp-docs", "os": FakeOS(["b", "d"]),
    }  # fmt: skip
    monkeypatch.setattr(rs, "_connect", lambda settings: conn)
    sleeps = []
    runners, ver, _ = ev.pinecone_runners(
        None, {}, ["dense", "hybrid", "hybrid_rerank"], 1.2, sleep=sleeps.append
    )
    assert ver == "7"
    dense, t = runners["dense"]("q")
    assert [m["chunk_id"] for m, _ in dense] == ["a", "b", "c"] and set(t) == {"dense"}
    hybrid, t = runners["hybrid"]("q")
    assert hybrid[0][0]["chunk_id"] == "b" and hybrid[0][1] > hybrid[1][1]  # in both legs
    assert {"dense", "bm25", "fuse"} <= set(t)
    ranked, t = runners["hybrid_rerank"]("q")
    assert [m["chunk_id"] for m, _ in ranked] == ["c", "d", "a", "b"]  # fake reverses fusion
    assert ranked[0][1] == pytest.approx(0.9) and "rerank" in t
    assert len(conn["index"].queries) == 1  # legs shared across the three methods
    runners["hybrid_rerank"]("q")
    assert sleeps and sleeps[0] > 0  # second call is throttled


# ------------------------------------------------------------------ ANN bench
def test_bench_recall_at_10_on_toy_vectors():
    rng = np.random.default_rng(0)
    mat = rng.normal(size=(40, 8))
    ids = [f"c{i}" for i in range(40)]
    queries = [rng.normal(size=8) for _ in range(5)]

    def exact(q):
        m = mat / np.linalg.norm(mat, axis=1, keepdims=True)
        return [ids[i] for i in np.argsort(-(m @ (q / np.linalg.norm(q))))[:10]]

    perfect = bench.run_bench(ids, mat, queries, exact, "v1")
    assert perfect["recall_at_10"]["point"] == 1.0
    assert (
        perfect["n_vectors"] == 40
        and perfect["n_queries"] == 5
        and perfect["index_version"] == "v1"
    )
    assert set(perfect["latency_ms"]) == {"ann", "exact"}
    assert set(perfect["latency_ms"]["ann"]) == {"p50", "p95"}
    half = bench.run_bench(ids, mat, queries, lambda q: exact(q)[:5] + ["nope"] * 5)
    assert half["recall_at_10"]["point"] == 0.5


# ------------------------------------------------------------------ reproduce rows
def toy_eval():
    def m(p):
        return {"point": p, "ci95": [p - 0.1, p + 0.1]}

    return {
        "n_answerable": 80,
        "methods": {
            k: {"recall@1": m(0.4), "recall@5": m(0.6), "mrr": m(0.5)} for k in ("fts5", "bm25")
        },
    }


def toy_bench():
    return {
        "n_vectors": 900, "n_queries": 100,
        "recall_at_10": {"point": 0.99, "ci95": [0.98, 1.0]},
        "latency_ms": {"ann": {"p50": 40.0, "p95": 90.0}, "exact": {"p50": 0.5, "p95": 1.0}},
    }  # fmt: skip


def test_reproduce_renders_retrieval_rows_only_when_recorded():
    base = {"steps": {}}
    assert repro.retrieval_rows(base) == []
    rows = repro.retrieval_rows({"retrieval_eval": toy_eval(), "retrieval_bench": toy_bench()})
    assert [r[0] for r in rows] == [
        "Retrieval, fts5", "Retrieval, bm25", "Retrieval, ANN benchmark"
    ]  # fmt: skip
    assert "recall@5 0.60 (95% CI 0.50 to 0.70)" in rows[0][1] and "MRR 0.50" in rows[0][1]
    assert "recall@10 against exact cosine 0.99 (95% CI 0.98 to 1.00)" in rows[2][1]


def test_reproduce_reads_recorded_files(tmp_path):
    assert repro.read_recorded(tmp_path / "none.json") is None
    p = tmp_path / "e.json"
    p.write_text(json.dumps(toy_eval()))
    assert repro.read_recorded(p)["n_answerable"] == 80


def test_render_table_includes_recorded_retrieval_rows():
    spec = importlib.util.spec_from_file_location(
        "test_repro_helpers", Path(__file__).parent / "test_reproduce.py"
    )
    helpers = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helpers)
    plain = repro.render_table(helpers._metrics())
    assert "Retrieval" not in plain
    both = repro.render_table(
        helpers._metrics(retrieval_eval=toy_eval(), retrieval_bench=toy_bench())
    )
    assert "| Retrieval, fts5 |" in both and "| Retrieval, ANN benchmark |" in both
