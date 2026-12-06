"""Turn md, mdx and AIM html into sections: a heading path plus a markdown body."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FRONT_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_TITLE_RE = re.compile(r"^title:\s*(.+?)\s*$", re.MULTILINE)
_JSX_TAG_RE = re.compile(r"</?[A-Z][\w.]*(?:\s[^<>]*?)?/?>")


@dataclass(frozen=True)
class Section:
    heading_path: str
    text: str


def _split(text: str, title: str = "") -> list[Section]:
    """Split by ATX headings (skipping fenced code), keeping the full heading path."""
    stack: list[tuple[int, str]] = [(0, title)] if title else []
    out: list[tuple[str, list[str]]] = [(" > ".join(h for _, h in stack), [])]
    fence = None
    for line in text.splitlines():
        marker = line.lstrip()[:3]
        if marker in ("```", "~~~"):
            fence = None if fence == marker else (fence or marker)
        elif fence is None and (m := _HEADING_RE.match(line)):
            level, head = len(m.group(1)), m.group(2).strip()
            if title and level == 1 and len(stack) == 1:
                stack = []  # the document's own h1 replaces the front-matter title
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, head))
            out.append((" > ".join(h for _, h in stack), []))
            continue
        out[-1][1].append(line)
    return [Section(p, body) for p, lines in out if (body := "\n".join(lines).strip())]


def parse_md(text: str) -> list[Section]:
    return _split(_FRONT_RE.sub("", text, count=1) if text.startswith("---") else text)


def parse_mdx(text: str) -> list[Section]:
    title = ""
    if m := _FRONT_RE.match(text):
        t = _TITLE_RE.search(m.group(1))
        title = t.group(1).strip("\"'") if t else ""
        text = text[m.end() :]
    kept, fence = [], None
    for line in text.splitlines():
        marker = line.lstrip()[:3]
        if marker in ("```", "~~~"):
            fence = None if fence == marker else (fence or marker)
        elif fence is None:
            if re.match(r"^(import|export)\s", line):
                continue
            line = _JSX_TAG_RE.sub("", line)
        kept.append(line)
    return _split("\n".join(kept), title)


class _Html(HTMLParser):
    _DROP = {"nav", "header", "footer", "script", "style"}
    _BLOCK = {"p", "li", "td", "th", "tr", "div", "br"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self._buf: list[str] = []
        self._drop = 0
        self._pre = 0
        self._head = 0

    def _flush(self) -> None:
        text = " ".join("".join(self._buf).split())
        if text:
            self.lines.append(f"{'#' * self._head} {text}" if self._head else text)
        self._buf = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in self._DROP:
            self._drop += 1
        elif self._drop:
            return
        elif tag == "pre":
            self._flush()
            self._pre += 1
            self.lines.append("```")
        elif re.fullmatch(r"h[1-6]", tag):
            self._flush()
            self._head = int(tag[1])
        elif tag in self._BLOCK and not self._pre:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag in self._DROP:
            self._drop = max(0, self._drop - 1)
        elif self._drop:
            return
        elif tag == "pre":
            self.lines.append("".join(self._buf).strip("\n"))
            self._buf = []
            self._pre = max(0, self._pre - 1)
            self.lines.append("```")
        elif re.fullmatch(r"h[1-6]", tag):
            self._flush()
            self._head = 0
        elif tag in self._BLOCK and not self._pre:
            self._flush()

    def handle_data(self, data: str) -> None:
        if not self._drop:
            self._buf.append(data)


def html_to_markdown(html: str) -> str:
    p = _Html()
    p.feed(html)
    p._flush()
    return "\n".join(p.lines)


def parse_html(text: str) -> list[Section]:
    return _split(html_to_markdown(text))


_PARSERS = {"md": parse_md, "mdx": parse_mdx, "html": parse_html}


def parse_file(path: Path, kind: str) -> list[Section]:
    return _PARSERS[kind](Path(path).read_text(encoding="utf-8", errors="replace"))


def _doc_url(entry: dict, rel: str) -> str:
    stem = re.sub(r"\.mdx?$", "", rel)
    stem = re.sub(r"(^|/)index$", "", stem)
    return entry["url_base"] + stem + (entry["url_suffix"] if stem else "")


def iter_corpus(
    build_dir: Path, manifest: dict, repo_root: Path, only: set[str] | None = None
) -> Iterator[tuple[str, str, str, str, Section]]:
    """Yield (source, path, url, licence, section) for project docs, AIM and stack repos."""
    build_dir = Path(build_dir)
    if only is None or "project" in only:
        from rtdp.agent.docs import allowed_paths

        for rel, p in allowed_paths(repo_root):
            for s in parse_file(p, "md"):
                yield "project", rel, rel, "project", s
    if only is None or "aim" in only:
        aim = manifest["aim"]
        for page in aim["pages"]:
            p = build_dir / "aim" / page["file"]
            if p.is_file():
                for s in parse_file(p, "html"):
                    yield "aim", page["file"], page["url"], aim["licence"], s
    if only is None or "stack" in only:
        for entry in manifest["stack"]:
            root = build_dir / "repos" / entry["name"]
            for p in sorted(root.rglob("*")):
                if p.suffix not in (".md", ".mdx") or not p.is_file() or ".git" in p.parts:
                    continue
                rel = p.relative_to(root).as_posix()
                if not any(rel.startswith(i.rstrip("/") + "/") for i in entry["include"]):
                    continue
                short = rel.removeprefix(entry["strip_prefix"])
                for s in parse_file(p, p.suffix[1:]):
                    yield f"stack/{entry['name']}", rel, _doc_url(entry, short), entry["licence"], s
