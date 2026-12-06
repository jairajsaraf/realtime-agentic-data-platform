"""Turn md, mdx and AIM html into sections: a heading path plus a markdown body."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from fnmatch import fnmatch
from html.parser import HTMLParser
from pathlib import Path


def glob_match(rel: str, globs: list[str]) -> bool:
    """fnmatch (`*` crosses `/`) or a dir prefix; one matcher for exclude and reinclude."""
    return any(fnmatch(rel, x) or rel.startswith(x.rstrip("/") + "/") for x in globs)


_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)(?:\s+#+)?\s*$")
_ANCHOR_RE = re.compile(r"\s*\{\s*#[\w-]+\s*\}\s*$")
_FRONT_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_TITLE_RE = re.compile(r"^title:\s*(.+?)\s*$", re.MULTILINE)
_JSX_TAG_RE = re.compile(r"</?[A-Z][\w.]*(?:\s[^<>]*?)?/?>")
_FENCE_RE = re.compile(r"\s*(`{3,}|~{3,})(.*)$")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_JS_BLOCK_RE = re.compile(r"^:::js[ \t]*\n.*?^:::[ \t]*$", re.DOTALL | re.MULTILINE)
_MARKER_RE = re.compile(r"^:::\w*[ \t]*$\n?", re.MULTILINE)
_MDX_COMMENT_RE = re.compile(r"\{/\*.*?\*/\}", re.DOTALL)


@dataclass(frozen=True)
class Section:
    heading_path: str
    text: str


def _fence(line: str, fence: tuple[str, int] | None) -> tuple[str, int] | None:
    """Next fence state: close only on the same char, a run >= the opener, no info string."""
    m = _FENCE_RE.match(line)
    if not m:
        return fence
    run, info = m.groups()
    if fence is None:
        return (run[0], len(run))
    if run[0] == fence[0] and len(run) >= fence[1] and not info.strip():
        return None
    return fence


def _front(text: str) -> tuple[str, str]:
    """Split YAML front matter off: (title or "", body)."""
    m = _FRONT_RE.match(text)
    if not m:
        return "", text
    t = _TITLE_RE.search(m.group(1))
    return (t.group(1).strip("\"'") if t else ""), text[m.end() :]


def _split(text: str, title: str = "") -> list[Section]:
    """Split by ATX headings (skipping fenced code), keeping the full heading path."""
    stack: list[tuple[int, str]] = [(0, title)] if title else []
    out: list[tuple[str, list[str]]] = [(" > ".join(h for _, h in stack), [])]
    fence = None
    for line in text.splitlines():
        was = fence
        fence = _fence(line, fence)
        if fence is None and was is None and (m := _HEADING_RE.match(line)):
            level, head = len(m.group(1)), _ANCHOR_RE.sub("", m.group(2).strip())
            if title and level == 1 and len(stack) == 1:
                stack = []  # the document's own h1 replaces the front-matter title
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, head))
            out.append((" > ".join(h for _, h in stack), []))
            continue
        out[-1][1].append(line)
    return [Section(p, body) for p, lines in out if (body := "\n".join(lines).strip())]


def parse_md(text: str, fallback: str = "") -> list[Section]:
    title, body = _front(text)
    return _split(_HTML_COMMENT_RE.sub("", body), title or fallback)


def _clean_prose(chunk: str) -> str:
    chunk = _MDX_COMMENT_RE.sub("", _HTML_COMMENT_RE.sub("", chunk))
    chunk = _JSX_TAG_RE.sub("", chunk)  # [^<>] spans newlines: multi-line opening tags go too
    kept, depth = [], 0
    for line in chunk.splitlines():
        if depth > 0 or re.match(r"^(import|export)\s", line):
            depth = max(
                0, depth + sum(line.count(c) for c in "({[") - sum(line.count(c) for c in ")}]")
            )
            continue
        kept.append(line)
    return _MARKER_RE.sub("", "\n".join(kept) + "\n")


def parse_mdx(text: str, fallback: str = "") -> list[Section]:
    title, text = _front(text)
    title = title or fallback
    text = _JS_BLOCK_RE.sub("", text)
    out, prose, fence = [], [], None
    for line in text.splitlines():
        was = fence
        fence = _fence(line, fence)
        if fence is None and was is None:
            prose.append(line)
            continue
        if was is None:  # opening fence line: flush prose first
            out.append(_clean_prose("\n".join(prose)))
            prose = []
        out.append(line + "\n")
    out.append(_clean_prose("\n".join(prose)))
    return _split("".join(out), title)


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
        elif tag == "br" and self._head:
            self._buf.append(" ")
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
        elif tag == "br" and self._head:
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
    # text before the first heading is the page breadcrumb, not content
    return [s for s in _split(html_to_markdown(text)) if s.heading_path]


_PARSERS = {"md": parse_md, "mdx": parse_mdx, "html": parse_html}


def parse_file(path: Path, kind: str) -> list[Section]:
    path = Path(path)
    text = path.read_text(encoding="utf-8", errors="replace")
    if kind == "html":
        return parse_html(text)
    # untitled pages get a heading from the file name; a front-matter title or an h1 replaces it
    stem = path.stem if path.stem != "index" else path.parent.name
    words = stem.replace("-", " ").replace("_", " ").strip()
    return _PARSERS[kind](text, words[:1].upper() + words[1:])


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
            root = (build_dir / "repos" / entry["name"]).resolve()
            files = []
            for inc in entry["include"]:
                files += sorted((root / inc).rglob("*"))
            for p in files:
                if p.suffix not in (".md", ".mdx") or p.is_symlink() or not p.is_file():
                    continue
                if not p.resolve().is_relative_to(root):
                    continue
                rel = p.relative_to(root).as_posix()
                if ".git" in rel.split("/") or (
                    glob_match(rel, entry["exclude"])
                    and not glob_match(rel, entry.get("reinclude", []))
                ):
                    continue
                short = rel.removeprefix(entry["strip_prefix"])
                for s in parse_file(p, p.suffix[1:]):
                    yield f"stack/{entry['name']}", rel, _doc_url(entry, short), entry["licence"], s
