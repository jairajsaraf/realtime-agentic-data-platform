"""The frozen retrieval eval set: schema, plan counts, and that every gold section exists."""

import json
from collections import Counter
from pathlib import Path

import pytest

from rtdp.config import Settings
from rtdp.rag.parse import iter_corpus
from rtdp.rag.sources import load_manifest

ROOT = Path(__file__).resolve().parents[1]
QUESTIONS = json.loads((ROOT / "tests/fixtures/retrieval_eval/questions.json").read_text("utf-8"))
QS = QUESTIONS["questions"]
TAGS = {"paraphrase", "identifier", "unanswerable"}
SOURCES = {"project", "aim", "stack"}
BUILD_DIR = Settings(_env_file=None).docs_build_dir  # the default the CLI fetches into
BUILD = BUILD_DIR if BUILD_DIR.is_absolute() else ROOT / BUILD_DIR


def _triples(only: set[str]) -> Counter:
    rows = iter_corpus(BUILD, load_manifest(), ROOT, only)
    return Counter((src, path, s.heading_path) for src, path, _u, _l, s in rows)


def _golds(kind: str):
    """(question id, triple) for the golds of one corpus kind: project, aim or stack/*."""
    out = [(q["id"], (g["source"], g["path"], g["heading_path"])) for q in QS for g in q["gold"]]
    return [(i, t) for i, t in out if t[0].split("/")[0] == kind]


def test_schema():
    assert QUESTIONS["version"] == 1 and set(QUESTIONS) == {"version", "questions"}
    assert [q["id"] for q in QS] == [f"q{n:03d}" for n in range(1, len(QS) + 1)]
    for q in QS:
        assert set(q) == {"id", "question", "source", "tag", "gold"}
        assert isinstance(q["question"], str) and q["question"].strip()
        assert q["source"] in SOURCES and q["tag"] in TAGS
        triples = [(g["source"], g["path"], g["heading_path"]) for g in q["gold"]]
        assert all(set(g) == {"source", "path", "heading_path"} for g in q["gold"])
        assert all(isinstance(v, str) and v for t in triples for v in t)
        assert len(set(triples)) == len(triples), q["id"]
        assert (q["gold"] == []) == (q["tag"] == "unanswerable"), q["id"]
        for src, _, _ in triples:  # the question's filter enum must contain its gold
            assert src == q["source"] or (q["source"] == "stack" and src.startswith("stack/"))
    assert len({q["question"] for q in QS}) == len(QS)


def test_counts_match_plan():
    by_source, by_tag = Counter(q["source"] for q in QS), Counter(q["tag"] for q in QS)
    assert 95 <= len(QS) <= 105
    assert 22 <= by_source["project"] <= 28
    assert 32 <= by_source["aim"] <= 38
    assert 37 <= by_source["stack"] <= 43
    assert 6 <= by_tag["unanswerable"] <= 10
    assert by_tag["paraphrase"] and by_tag["identifier"]


def test_at_most_three_questions_per_primary_file():
    primary = Counter((q["gold"][0]["source"], q["gold"][0]["path"]) for q in QS if q["gold"])
    assert max(primary.values()) <= 3, primary.most_common(3)


def test_project_golds_exist():
    have = _triples({"project"})
    missing = [(i, t) for i, t in _golds("project") if have[t] != 1]  # exactly one section each
    assert not missing, missing


@pytest.mark.parametrize("kind", ["aim", "stack"])
def test_fetched_golds_exist(kind):
    if not BUILD.is_dir():
        pytest.skip(f"no fetched corpus at {BUILD_DIR}/ (run `rtdp docs-index fetch`)")
    have = _triples({kind})
    golds = _golds(kind)
    assert golds
    missing = [(i, t) for i, t in golds if have[t] != 1]  # exactly one section each
    assert not missing, missing
