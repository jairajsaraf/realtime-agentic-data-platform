"""Boundary test for the Stage D agent package (runs on the DEFAULT install, no extra needed).

Enforces the architecture rule `agent -> HTTP API` only, mirroring the MCP boundary test in
tests/test_mcp_cli.py: every import in src/rtdp/agent/*.py is inspected via ast, so a direct
query/catalog/table/ingest access path can never creep into the agent unnoticed.
"""

from __future__ import annotations

import ast
from pathlib import Path

_AGENT_PACKAGE = "rtdp.agent"
_AGENT_DIR = Path(__file__).resolve().parents[1] / "src" / "rtdp" / "agent"

# rtdp modules outside the agent package the agent may import: config, the telemetry boundary,
# and rtdp.rag (the hybrid docs search; it has its own boundary test, tests/test_rag_boundary.py).
_ALLOWED_RTDP_IMPORTS = {"rtdp.config", "rtdp.telemetry"}
# Data-plane packages that must never appear (query/catalog/table/ingest access paths).
_FORBIDDEN_TOP_LEVEL = {"duckdb", "pyiceberg", "boto3", "pandas", "pandera", "pyarrow"}


def _is_rag(module: str) -> bool:
    return module == "rtdp.rag" or module.startswith("rtdp.rag.")


def _imports_of(path: Path) -> set[str]:
    """Absolute module names imported by a file, resolving relative imports in rtdp.agent."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                found.add(node.module or "")
            else:
                parts = _AGENT_PACKAGE.split(".")
                base = parts[: len(parts) - (node.level - 1)]
                if node.module:
                    found.add(".".join([*base, node.module]))
                else:
                    # `from . import dq` / `from .. import query`: the names ARE the modules.
                    found.update(".".join([*base, alias.name]) for alias in node.names)
    return found


def test_agent_package_respects_api_boundary():
    """The agent reaches data ONLY via HTTP: no query/catalog/table/ingest imports."""
    py_files = sorted(_AGENT_DIR.glob("*.py"))
    assert py_files, f"no sources found under {_AGENT_DIR}"
    for py in py_files:
        for module in _imports_of(py):
            top = module.partition(".")[0]
            assert top not in _FORBIDDEN_TOP_LEVEL, f"{py.name} imports {module}"
            if top == "rtdp" and not module.startswith(f"{_AGENT_PACKAGE}."):
                assert module in _ALLOWED_RTDP_IMPORTS or _is_rag(module), (
                    f"{py.name} imports {module}; only {_ALLOWED_RTDP_IMPORTS} and "
                    f"{_AGENT_PACKAGE}.* are allowed"
                )


def test_boundary_check_catches_a_forbidden_import(tmp_path):
    """Guard against a vacuous pass: the resolver must see relative and absolute imports."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        "from .. import query\nfrom ..catalog import build_catalog\nimport duckdb\n",
        encoding="utf-8",
    )
    assert _imports_of(probe) == {"rtdp.query", "rtdp.catalog", "duckdb"}


# ---- docs.py: the one module allowed to read files, and only via in-memory SQLite ----
_DOCS_MODULE = "docs.py"
_DOCS_ALLOWED_IMPORTS = {"__future__", "functools", "pathlib", "re", "sqlite3", "typing"}
# Relative imports in docs.py (from the rtdp.agent package): the lazy hybrid search and, for
# type annotations only, Settings. Anything else (e.g. ..query) is a violation.
_DOCS_ALLOWED_RELATIVE = {"rag", "config"}
_FILE_READS = {"open", "read_text", "read_bytes"}


def _call_name(node: ast.Call) -> str | None:
    f = node.func
    return f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else None


def _docs_violations(path: Path, source: str | None = None) -> list[str]:
    """Violations of the docs-search rules; the file named docs.py is the exempt module."""
    tree = ast.parse(source if source is not None else path.read_text(encoding="utf-8"))
    is_docs = path.name == _DOCS_MODULE
    found: list[str] = []
    for node in ast.walk(tree):
        tops: list[str] = []
        if isinstance(node, ast.Import):
            tops = [a.name.partition(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            rel_ok = node.level == 2 and (node.module or "") in _DOCS_ALLOWED_RELATIVE
            tops = (
                ["rtdp.rag" if rel_ok else "."]
                if node.level
                else [(node.module or "").partition(".")[0]]
            )
        for top in tops:
            if not is_docs and top == "sqlite3":
                found.append(f"{path.name}: imports sqlite3")
            if is_docs and top not in _DOCS_ALLOWED_IMPORTS and top != "rtdp.rag":
                found.append(f"{path.name}: imports {top!r}")
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node)
        if not is_docs and name in _FILE_READS:
            found.append(f"{path.name}: calls {name}")
        if is_docs and name in {"open", "read_bytes"}:
            found.append(f"{path.name}: calls {name}")
        if is_docs and name == "connect":
            ok = (
                not node.keywords
                and len(node.args) == 1
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == ":memory:"
            )
            if not ok:
                found.append(f"{path.name}: connect() is not exactly connect(':memory:')")
    return found


def test_only_docs_module_reads_files_and_only_in_memory_sqlite():
    assert (_AGENT_DIR / _DOCS_MODULE).is_file()
    for py in sorted(_AGENT_DIR.glob("*.py")):
        assert _docs_violations(py) == [], py.name


def test_docs_rules_catch_violations(tmp_path):
    # Aliases and indirect reads (io.open through a helper, etc.) are not matched by call name;
    # the docs.py import allowlist covers them (no os, io, shutil, glob, rtdp ... imports).
    other = tmp_path / "other.py"
    other_src = "import sqlite3\nfrom pathlib import Path\nPath('x').read_text()\n"
    assert _docs_violations(other, other_src) == [
        "other.py: imports sqlite3",
        "other.py: calls read_text",
    ]
    docs = tmp_path / _DOCS_MODULE
    for src, expect in [
        ("import os\n", "imports 'os'"),
        ("from ..rag import search\n", None),
        ("from ..query import x\n", "imports '.'"),
        ("import sqlite3\nsqlite3.connect('catalog.db')\n", "connect()"),
        ("import sqlite3\nsqlite3.connect(':memory:', uri=True)\n", "connect()"),
        ("open('x')\n", "calls open"),
        ("p.read_bytes()\n", "calls read_bytes"),
    ]:
        found = _docs_violations(docs, src)
        assert (found == []) if expect is None else any(expect in v for v in found), src
    assert (
        _docs_violations(docs, "import sqlite3\nsqlite3.connect(':memory:')\np.read_text()\n") == []
    )
