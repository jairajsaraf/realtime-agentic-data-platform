"""Fetch the docs corpus: sparse git checkouts at pinned commits and sha256-pinned AIM pages."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path

import httpx

USER_AGENT = "rtdp-docs-fetch"
DEFAULT_BUILD_DIR = "_rag_build"


class FetchError(RuntimeError):
    pass


def load_manifest(path: Path | None = None) -> dict:
    path = path or Path(__file__).with_name("sources.json")
    return json.loads(path.read_text(encoding="utf-8"))


def sparse_patterns(entry: dict) -> list[str]:
    """Gitignore-style no-cone patterns: the include dirs, the licence, minus the excludes."""
    pats = [f"/{p.strip('/')}/" for p in entry["include"]] + [f"/{entry['licence_file']}"]
    return pats + [f"!/{p.strip('/')}" for p in entry["exclude"]]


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


def _head(dest: Path) -> str | None:
    r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=dest, capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def fetch_repo(entry: dict, build_dir: Path, url: str | None = None) -> Path:
    dest = build_dir / "repos" / entry["name"]
    if dest.is_dir() and _head(dest) == entry["commit"]:
        return dest  # idempotent: already at the pinned commit
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    for argv in git_commands(entry, url):
        r = subprocess.run(argv, cwd=dest, capture_output=True, text=True)
        if r.returncode:
            raise FetchError(f"{entry['name']}: `{' '.join(argv[:3])}` failed: {r.stderr.strip()}")
    lic = dest / entry["licence_file"]
    (build_dir / "licences").mkdir(parents=True, exist_ok=True)
    if lic.is_file():
        shutil.copyfile(lic, build_dir / "licences" / f"{entry['name']}.txt")
    return dest


def _download(url: str) -> bytes:
    r = httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True)
    r.raise_for_status()
    return r.content


def fetch_aim(aim: dict, build_dir: Path, delay: float = 0.5) -> list[Path]:
    out = []
    for page in aim["pages"]:
        dest = build_dir / "aim" / page["file"]
        if dest.is_file() and hashlib.sha256(dest.read_bytes()).hexdigest() == page["sha256"]:
            out.append(dest)
            continue
        data = _download(page["url"])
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
