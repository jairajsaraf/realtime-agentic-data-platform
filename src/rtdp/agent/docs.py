"""Lexical search over the project's tracked markdown docs.

This is the one exception to the agent's HTTP-only rule: it reads a fixed allowlist of tracked
markdown files (README, RUNBOOK, deploy guides, ADRs) and nothing else. Never tables, the
catalog, DuckDB/Iceberg, ingest or maintenance code. The index is an in-memory SQLite FTS5
table, so no file or database is ever written or opened.
"""

from __future__ import annotations

import functools
import re
import sqlite3
from pathlib import Path

DOC_FILES: tuple[str, ...] = (
    "README.md",
    "RUNBOOK.md",
    "deploy/README.md",
    "deploy/observability/README.md",
    "deploy/hf-space/README.md",
)
ADR_GLOB = "docs/adr/*.md"
_ADR_RE = re.compile(r"docs/adr/[\w.\-]+\.md")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.*)")


class DocsUnavailable(RuntimeError):
    """The docs cannot be searched here (not a repo checkout, or no FTS5)."""


def default_root() -> Path | None:
    """The repo root in a source checkout, else the docs packaged with the wheel, else None."""
    here = Path(__file__).resolve()
    if here.parents[2].name == "src" and (here.parents[3] / "pyproject.toml").is_file():
        return here.parents[3]
    packaged = Path(__file__).with_name("_docs")
    return packaged if packaged.is_dir() else None


def is_allowed(root: Path, rel: str) -> bool:
    """True for an allowlisted relative posix path that is a real (unsymlinked) file in root."""
    if "\\" in rel or rel.startswith("/") or ".." in rel.split("/"):
        return False
    if rel not in DOC_FILES and not _ADR_RE.fullmatch(rel):
        return False
    root = root.resolve()
    path = root.joinpath(*rel.split("/"))
    # Resolved == lexical rejects a symlinked file or directory anywhere below root.
    return path.is_file() and path.resolve() == path


def allowed_paths(root: Path) -> list[tuple[str, Path]]:
    root = root.resolve()
    adrs = sorted(p.relative_to(root).as_posix() for p in (root / "docs" / "adr").glob("*.md"))
    return [
        (rel, root.joinpath(*rel.split("/")))
        for rel in (*DOC_FILES, *adrs)
        if is_allowed(root, rel)
    ]


def _sections(text: str) -> list[tuple[str, str]]:
    """Split by ATX headings, ignoring heading-looking lines inside fenced code blocks."""
    out: list[tuple[str, list[str]]] = [("", [])]
    fence = None
    for line in text.splitlines():
        marker = line.lstrip()[:3]
        if marker in ("```", "~~~"):
            fence = None if fence == marker else (fence or marker)
        elif fence is None and (m := _HEADING_RE.match(line)):
            out.append((m.group(1).strip(), []))
            continue
        out[-1][1].append(line)
    return [(h, body) for h, lines in out if (body := "\n".join(lines).strip()) or h]


@functools.lru_cache(maxsize=4)
def _load(root: Path) -> tuple[tuple[str, str, str], ...]:
    # ponytail: cached per process; a concurrent first call may parse twice, harmless.
    rows = []
    for rel, path in allowed_paths(root):
        for heading, body in _sections(path.read_text(encoding="utf-8")):
            rows.append((rel, heading, body))
    return tuple(rows)


def _rows(root: Path | None) -> tuple[tuple[str, str, str], ...]:
    root = root if root is not None else default_root()
    return _load(root) if root is not None else ()


def available(root: Path | None = None) -> bool:
    """True when the tracked docs are present, i.e. search() would not raise DocsUnavailable."""
    return bool(_rows(root))


def search(query: str, limit: int = 5, root: Path | None = None) -> dict:
    rows = _rows(root)
    if not rows:
        raise DocsUnavailable("tracked docs are not available in this install")
    q = query[:500]
    tokens = re.findall(r"\w+", q)[:32]
    if not tokens:
        raise ValueError("query has no searchable words")
    # Every token is a quoted FTS5 string, so operators (NEAR, AND, *, -, ^, :) are plain words.
    match = " OR ".join(f'"{t}"' for t in tokens)
    limit = max(1, min(int(limit), 10))
    con = sqlite3.connect(":memory:")
    try:
        con.execute(
            "CREATE VIRTUAL TABLE docs USING fts5(file UNINDEXED, heading, body, "
            "tokenize='porter unicode61')"
        )
        con.executemany("INSERT INTO docs VALUES (?, ?, ?)", rows)
        hits = con.execute(
            "SELECT file, heading, snippet(docs, 2, '[', ']', '...', 24) FROM docs "
            "WHERE docs MATCH ? ORDER BY rank LIMIT ?",
            (match, limit),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "fts5" in str(exc).lower():
            raise DocsUnavailable(
                "docs search unavailable: this Python's sqlite3 has no FTS5"
            ) from None
        raise DocsUnavailable(f"docs search failed: {type(exc).__name__}") from None
    finally:
        con.close()
    return {
        "query": q,
        "results": [{"file": f, "heading": h, "snippet": s} for f, h, s in hits],
        "files_indexed": sorted({r[0] for r in rows}),
    }
