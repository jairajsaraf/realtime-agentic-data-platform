"""Boundary test for rtdp.rag (runs on the DEFAULT install, no extra needed).

The docs search stack must never reach the data plane: no query, catalog, table, object-store,
ingest or maintenance imports, at top level or lazily inside a function.
"""

from __future__ import annotations

import ast
from pathlib import Path

_RAG_DIR = Path(__file__).resolve().parents[1] / "src" / "rtdp" / "rag"
_FORBIDDEN_TOP_LEVEL = {"duckdb", "pyiceberg", "boto3"}
_FORBIDDEN_RTDP = {"rtdp.query", "rtdp.catalog", "rtdp.ingest", "rtdp.maintenance"}


def _imports_of(path: Path, package: str = "rtdp.rag") -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                found.add(node.module or "")
                continue
            base = package.split(".")[: len(package.split(".")) - (node.level - 1)]
            if node.module:
                found.add(".".join([*base, node.module]))
            else:
                found.update(".".join([*base, alias.name]) for alias in node.names)
    return found


def _violations(path: Path) -> list[str]:
    bad = []
    for module in _imports_of(path):
        top = module.partition(".")[0]
        if top in _FORBIDDEN_TOP_LEVEL or any(
            module == m or module.startswith(m + ".") for m in _FORBIDDEN_RTDP
        ):
            bad.append(f"{path.name} imports {module}")
    return bad


def test_rag_package_respects_data_plane_boundary():
    py_files = sorted(_RAG_DIR.glob("*.py"))
    assert py_files, f"no sources found under {_RAG_DIR}"
    for py in py_files:
        assert _violations(py) == [], py.name


def test_rag_boundary_check_catches_forbidden_imports(tmp_path):
    probe = tmp_path / "probe.py"
    probe.write_text(
        "from .. import query\nfrom ..catalog import x\nimport duckdb\n"
        "def f():\n    import boto3\n    from pyiceberg import catalog\n"
        "    from ..ingest import run\n    from .. import maintenance\n",
        encoding="utf-8",
    )
    assert len(_violations(probe)) == 7
