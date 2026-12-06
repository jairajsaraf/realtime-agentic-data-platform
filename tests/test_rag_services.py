"""Real OpenSearch container checks (CI `rag-services` job; plain http, security plugin off).

Set RTDP_TEST_OPENSEARCH_URL (e.g. http://localhost:9200) to run. Pinecone Local is end-of-life,
so Pinecone is covered by fakes in test_rag_build.py instead.
"""

import os

import pytest

pytest.importorskip("opensearchpy")
from opensearchpy import OpenSearch, helpers  # noqa: E402

from rtdp.rag.chunk import Chunk  # noqa: E402
from rtdp.rag.store import INDEX_BODY, os_doc  # noqa: E402

URL = os.environ.get("RTDP_TEST_OPENSEARCH_URL")
pytestmark = [
    pytest.mark.rag_services,
    pytest.mark.skipif(not URL, reason="RTDP_TEST_OPENSEARCH_URL not set"),
]

IDX = "rtdp-docs-test-v1"


@pytest.fixture
def client():
    c = OpenSearch(hosts=[URL], use_ssl=False)
    c.indices.delete(index=IDX, ignore_unavailable=True)
    yield c
    c.indices.delete(index=IDX, ignore_unavailable=True)


def test_versioned_index_bm25_filter_and_delete(client):
    texts = [("project", "Iceberg snapshots allow time travel queries")] + [
        ("aim", f"Airspace class {i} requires radio contact") for i in range(9)
    ]
    chunks = [
        Chunk(f"id{i}", t, s, f"{s}/{i}.md", "u", "H", "lic") for i, (s, t) in enumerate(texts)
    ]
    client.indices.create(index=IDX, body=INDEX_BODY)
    helpers.bulk(client, (os_doc(c, IDX) for c in chunks))
    client.indices.refresh(index=IDX)
    assert client.count(index=IDX)["count"] == 10
    hits = client.search(index=IDX, body={"query": {"match": {"text": "snapshot time travel"}}})
    assert hits["hits"]["hits"][0]["_id"] == "id0"
    body = {
        "query": {
            "bool": {"must": {"match": {"text": "radio"}}, "filter": {"term": {"source": "aim"}}}
        }
    }
    assert client.search(index=IDX, body=body)["hits"]["total"]["value"] == 9
    body["query"]["bool"]["filter"]["term"]["source"] = "project"
    assert client.search(index=IDX, body=body)["hits"]["total"]["value"] == 0
    client.indices.delete(index=IDX)
    assert not client.indices.exists(index=IDX)
