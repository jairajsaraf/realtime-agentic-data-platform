"""Fetch the docs corpus: sparse git checkouts at pinned commits and sha256-pinned AIM pages."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
from pathlib import Path

import httpx

from rtdp.rag.parse import glob_match


class FetchError(RuntimeError):
    pass


def _plain(name: str) -> bool:
    """A single path component: no separators, and never "." or ".." (they are used as paths)."""
    return bool(re.fullmatch(r"[\w.-]+", name)) and name not in {".", ".."}


def load_manifest(path: Path | None = None) -> dict:
    path = path or Path(__file__).with_name("sources.json")
    m = json.loads(path.read_text(encoding="utf-8"))
    for e in m["stack"]:
        if not re.fullmatch(r"[0-9a-f]{40}", e["commit"]) or not _plain(e["name"]):
            raise FetchError(
                f"bad manifest entry {e.get('name')!r}: need a 40-hex commit and a plain name"
            )
    for p in m["aim"]["pages"]:
        if not _plain(p["file"]):
            raise FetchError(f"bad AIM file name {p['file']!r}")
    return m


def sparse_patterns(entry: dict) -> list[str]:
    """Gitignore-style no-cone patterns: the include dirs, the licence, minus the excludes."""
    pats = [f"/{p.strip('/')}/" for p in entry["include"]] + [f"/{entry['licence_file']}"]
    # git cannot re-include under a negated dir, so an exclude with a reinclude beneath it gets no
    # negation; the parse-time filter stays authoritative.
    keep = entry.get("reinclude", [])
    return pats + [
        f"!/{p.strip('/')}" for p in entry["exclude"] if not any(glob_match(r, [p]) for r in keep)
    ]


def git_commands(entry: dict, url: str | None = None) -> list[list[str]]:
    """The git argv sequence (run inside the checkout dir) that pins one repo to its commit."""
    sha = entry["commit"]
    return [
        ["git", "init", "-q"],
        ["git", "remote", "add", "origin", url or f"https://github.com/{entry['repo']}.git"],
        ["git", "fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", sha],
        ["git", "sparse-checkout", "set", "--no-cone", *sparse_patterns(entry)],
        ["git", "checkout", "-q", sha],
    ]


def _git(argv: list[str], cwd: Path) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
    except FileNotFoundError as e:
        raise FetchError("git is not installed") from e


def _head(dest: Path) -> str | None:
    r = _git(["git", "rev-parse", "HEAD"], dest)
    return r.stdout.strip() if r.returncode == 0 else None


def _writable_retry(func, path, _exc) -> None:
    """rmtree onexc: git packs are read-only on Windows; chmod and retry."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def fetch_repo(entry: dict, build_dir: Path, url: str | None = None) -> Path:
    dest = build_dir / "repos" / entry["name"]
    if dest.is_dir() and _head(dest) == entry["commit"]:
        # already at the pinned commit; the include/exclude set may still have changed
        argv = next(a for a in git_commands(entry, url) if a[1] == "sparse-checkout")
        r = _git(argv, dest)
        if r.returncode:
            raise FetchError(f"{entry['name']}: sparse-checkout failed: {r.stderr.strip()}")
        return dest
    if dest.exists():
        shutil.rmtree(dest, onexc=_writable_retry)
    dest.mkdir(parents=True)
    for argv in git_commands(entry, url):
        r = _git(argv, dest)
        if r.returncode:
            raise FetchError(f"{entry['name']}: `{' '.join(argv[:3])}` failed: {r.stderr.strip()}")
    lic = dest / entry["licence_file"]
    (build_dir / "licences").mkdir(parents=True, exist_ok=True)
    if lic.is_file():
        shutil.copyfile(lic, build_dir / "licences" / f"{entry['name']}.txt")
    return dest


def _download(url: str) -> bytes:
    r = httpx.get(url, timeout=60, follow_redirects=True)
    r.raise_for_status()
    return r.content


def _fetch_page(page: dict) -> bytes:
    try:
        return _download(page["url"])
    except httpx.HTTPError as e:
        raise FetchError(f"AIM page {page['file']}: download failed: {e}") from e


def fetch_aim(aim: dict, build_dir: Path, delay: float = 1.0) -> list[Path]:
    out = []
    for page in aim["pages"]:
        dest = build_dir / "aim" / page["file"]
        if dest.is_file() and hashlib.sha256(dest.read_bytes()).hexdigest() == page["sha256"]:
            out.append(dest)
            continue
        data = _fetch_page(page)
        got = hashlib.sha256(data).hexdigest()
        if got != page["sha256"]:
            raise FetchError(
                f"AIM page {page['file']}: sha256 {got} != pinned {page['sha256']}. "
                "AIM pages change each change cycle; update sources.json pins."
            )
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        out.append(dest)
        time.sleep(delay)
    return out
