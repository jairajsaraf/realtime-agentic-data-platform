"""rtdp.rag.search must import and degrade to RagUnavailable without the [rag] extra."""

import subprocess
import sys

SCRIPT = """
import sys
for m in ("langchain_classic", "langchain_pinecone", "langchain_text_splitters",
          "opensearchpy", "pinecone"):
    sys.modules[m] = None
from pydantic import SecretStr
from rtdp.config import Settings
from rtdp.rag.search import RagUnavailable, search
try:
    search(Settings(docs_pinecone_api_key=SecretStr("test-key")), "q")
except RagUnavailable as e:
    assert e.code == "no_extra", e.code
    print("ok")
"""


def test_search_imports_and_raises_unavailable_without_extra():
    out = subprocess.run(
        [sys.executable, "-I", "-c", SCRIPT], capture_output=True, text=True, timeout=120
    )
    assert out.stdout.strip() == "ok", out.stderr
