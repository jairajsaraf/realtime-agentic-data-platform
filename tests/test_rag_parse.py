import hashlib
import subprocess

import pytest

from rtdp.rag import sources
from rtdp.rag.parse import iter_corpus, parse_html, parse_md, parse_mdx


def test_md_heading_paths_and_fenced_false_headings():
    text = "# Install\nintro\n## Linux\n```\n# not a heading\n```\nbody\n# Usage\nrun"
    got = {s.heading_path: s.text for s in parse_md(text)}
    assert set(got) == {"Install", "Install > Linux", "Usage"}
    assert "# not a heading" in got["Install > Linux"]


def test_mdx_strips_jsx_imports_front_matter_keeps_code():
    text = (
        '---\ntitle: "My Page"\n---\nimport X from "x"\n\nintro\n'
        "<Note>keep me</Note>\n## Sub\n```py\n<Keep/>\nimport os\n```\n"
    )
    secs = {s.heading_path: s.text for s in parse_mdx(text)}
    assert secs["My Page"].startswith("intro") and "keep me" in secs["My Page"]
    assert "import X" not in secs["My Page"] and "<Note>" not in secs["My Page"]
    assert "<Keep/>" in secs["My Page > Sub"] and "import os" in secs["My Page > Sub"]


def test_html_conversion():
    html = (
        "<nav>menu</nav><script>x()</script><h1>Chapter 4</h1><h2>4-1 Intro</h2>"
        "<p>Hello <b>pilot</b></p><ul><li>one</li><li>two</li></ul>"
        "<pre><code>A  B</code></pre><footer>foot</footer>"
    )
    secs = {s.heading_path: s.text for s in parse_html(html)}
    assert set(secs) == {"Chapter 4 > 4-1 Intro"}
    body = secs["Chapter 4 > 4-1 Intro"]
    assert "Hello pilot" in body and "one\ntwo" in body and "```\nA  B\n```" in body
    assert "menu" not in body and "foot" not in body and "x()" not in body


def test_aim_sha256_mismatch(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "_download", lambda url: b"changed")
    aim = {"pages": [{"file": "a.html", "url": "https://x/a", "sha256": "0" * 64}]}
    with pytest.raises(sources.FetchError, match=r"a\.html.*update sources\.json pins"):
        sources.fetch_aim(aim, tmp_path, delay=0)


def test_aim_download_ok(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "_download", lambda url: b"<p>hi</p>")
    sha = hashlib.sha256(b"<p>hi</p>").hexdigest()
    aim = {"pages": [{"file": "a.html", "url": "u", "sha256": sha}]}
    assert sources.fetch_aim(aim, tmp_path, delay=0)[0].read_bytes() == b"<p>hi</p>"


def test_git_commands_and_patterns():
    entry = {
        "name": "n",
        "repo": "o/r",
        "commit": "abc",
        "include": ["docs"],
        "exclude": ["docs/old"],
        "licence_file": "LICENSE",
    }
    assert sources.sparse_patterns(entry) == ["/docs/", "/LICENSE", "!/docs/old"]
    cmds = sources.git_commands(entry)
    assert ["git", "fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", "abc"] in cmds
    assert cmds[-1] == ["git", "checkout", "-q", "abc"]


def test_fetch_repo_local_and_idempotent(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    run = lambda *a: subprocess.run(  # noqa: E731
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=src, check=True
    )
    run("init", "-q")
    (src / "docs").mkdir()
    (src / "docs" / "a.md").write_text("# A\nbody")
    (src / "LICENSE").write_text("MIT")
    run("add", ".")
    run("commit", "-qm", "x")
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=src, text=True).strip()
    run("config", "uploadpack.allowAnySHA1InWant", "true")
    entry = {
        "name": "n",
        "repo": "o/r",
        "commit": sha,
        "include": ["docs"],
        "exclude": [],
        "licence_file": "LICENSE",
        "licence": "MIT",
        "strip_prefix": "docs/",
        "url_base": "https://e/",
        "url_suffix": "/",
    }
    dest = sources.fetch_repo(entry, tmp_path / "b", url=src.as_uri())
    assert (dest / "docs" / "a.md").read_text() == "# A" + chr(10) + "body"
    assert (tmp_path / "b" / "licences" / "n.txt").read_text() == "MIT"
    marker = dest / "marker"
    marker.write_text("x")
    sources.fetch_repo(entry, tmp_path / "b", url="file:///nonexistent")  # already pinned: no-op
    assert marker.exists()
    manifest = {"stack": [entry]}
    rows = list(iter_corpus(tmp_path / "b", manifest, tmp_path, {"stack"}))
    assert [(r[0], r[1], r[2], r[3], r[4].heading_path) for r in rows] == [
        ("stack/n", "docs/a.md", "https://e/a/", "MIT", "A")
    ]
