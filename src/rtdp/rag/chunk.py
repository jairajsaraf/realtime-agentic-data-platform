"""Heading-aware chunking of parsed docs sections (Stage F). Needs the optional [rag] extra."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from langchain_text_splitters import RecursiveCharacterTextSplitter

CHUNK_WORDS = 300
CHUNK_OVERLAP_WORDS = 40
CHUNK_MAX_CHARS = 2400
CHUNK_MAX_OVERLAP_CHARS = 200
EMBED_MODEL = "llama-text-embed-v2"
EMBED_DIM = 1024
MAX_OCCURRENCES = 20
MAX_HEADING_CHARS = 300

_words = RecursiveCharacterTextSplitter(
    chunk_size=CHUNK_WORDS,
    chunk_overlap=CHUNK_OVERLAP_WORDS,
    length_function=lambda t: len(t.split()),
)
# Space-less text (code, minified) has no word boundaries, so cap by characters as well.
_chars = RecursiveCharacterTextSplitter(
    chunk_size=CHUNK_MAX_CHARS, chunk_overlap=CHUNK_MAX_OVERLAP_CHARS
)


@dataclass
class Chunk:
    id: str
    text: str
    source: str
    path: str
    url: str
    heading_path: str
    licence: str
    occurrences: list[dict] = field(default_factory=list)
    occurrence_count: int = 1

    @property
    def source_group(self) -> str:
        """project | aim | stack: the search filter vocabulary (`stack/<name>` -> `stack`)."""
        return self.source.partition("/")[0]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


def _windows(text: str) -> list[str]:
    out: list[str] = []
    for w in _words.split_text(text):
        out += _chars.split_text(w) if len(w) > CHUNK_MAX_CHARS else [w]
    return out


def chunk_sections(rows) -> list[Chunk]:
    """rows: (source, path, url, licence, section) as yielded by rtdp.rag.parse.iter_corpus."""
    seen: dict[str, Chunk] = {}
    for source, path, url, licence, section in rows:
        for window in _windows(section.text):
            heading = section.heading_path
            shown = heading
            if len(shown) > MAX_HEADING_CHARS:
                shown = shown[: MAX_HEADING_CHARS - 1] + "…"
            text = f"{shown}\n\n{window}" if heading else window
            where = {
                "source": source,
                "path": path,
                "heading_path": heading[:MAX_HEADING_CHARS],
                "url": url,
            }
            first = seen.get(_norm(text))
            if first is not None:
                first.occurrence_count += 1
                if len(first.occurrences) < MAX_OCCURRENCES:
                    first.occurrences.append(where)
                continue
            cid = hashlib.sha256(f"{source}|{path}|{heading}|{window}".encode()).hexdigest()
            seen[_norm(text)] = Chunk(
                cid, text, source, path, url, heading, licence, occurrences=[where]
            )
    return list(seen.values())
