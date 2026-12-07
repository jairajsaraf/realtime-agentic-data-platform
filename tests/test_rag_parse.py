import hashlib
import subprocess

import pytest

from rtdp.rag import sources
from rtdp.rag.parse import glob_match, iter_corpus, parse_html, parse_md, parse_mdx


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
    # same commit, new exclude: the early-return path re-applies the sparse set
    sources.fetch_repo(
        {**entry, "exclude": ["docs/a.md"]}, tmp_path / "b", url="file:///nonexistent"
    )
    assert not (dest / "docs" / "a.md").exists()


def test_md_anchor_stripped_and_trailing_hash_kept():
    got = [
        s.heading_path
        for s in parse_md("# First Steps { #first-steps }\na\n## Using C#\nb\n## Q ##\nc")
    ]
    assert got == ["First Steps", "First Steps > Using C#", "First Steps > Q"]


def test_md_front_matter_title_and_html_comments():
    text = "---\ntitle: Window Functions\n---\n<!-- licence\nheader -->\nintro\n## Sub\nx"
    got = {s.heading_path: s.text for s in parse_md(text)}
    assert got == {"Window Functions": "intro", "Window Functions > Sub": "x"}


def test_fence_needs_matching_char_and_length():
    text = "# A\n````md\n```\n# no\n```\n````\n## B\nz\n~~~\n```\n# no2\n~~~\n"
    paths = [s.heading_path for s in parse_md(text)]
    assert paths == ["A", "A > B"]


def test_mdx_comments_multiline_tags_exports_and_js_blocks():
    text = (
        '# T\n{/* a\nb */}\n<Card\n  title="x"\n>\ninner\n</Card>\n'
        "export const a = {\n  b: 1,\n}\nafter\n"
        ":::python\npy text\n:::\n\n:::js\njs text\n```js\n# nope\n```\n:::\n"
    )
    (s,) = parse_mdx(text)
    assert s.heading_path == "T"
    assert s.text.split() == ["inner", "after", "py", "text"]


def test_html_br_in_heading_is_a_space():
    secs = parse_html("<h2>Part 1<br>Title</h2><p>body</p>")
    assert [s.heading_path for s in secs] == ["Part 1 Title"]


def test_load_manifest_validates(tmp_path):
    import json

    bad = {"stack": [{"name": "../x", "commit": "abc"}], "aim": {"pages": []}}
    f = tmp_path / "m.json"
    f.write_text(json.dumps(bad))
    with pytest.raises(sources.FetchError):
        sources.load_manifest(f)
    assert sources.load_manifest()["stack"]


@pytest.mark.parametrize("name", [".", ".."])
def test_load_manifest_rejects_dot_names(tmp_path, name):
    import json

    sha = "a" * 40
    for bad in (
        {"stack": [{"name": name, "commit": sha}], "aim": {"pages": []}},
        {"stack": [], "aim": {"pages": [{"file": name}]}},
    ):
        f = tmp_path / "m.json"
        f.write_text(json.dumps(bad))
        with pytest.raises(sources.FetchError):
            sources.load_manifest(f)


def test_iter_corpus_skips_excluded_and_symlinks(tmp_path):
    root = tmp_path / "repos" / "n" / "docs"
    (root / "old").mkdir(parents=True)
    (root / "a.md").write_text("# A\nx")
    (root / "old" / "b.md").write_text("# B\nx")
    (root / "c-js.mdx").write_text("# C\nx")
    try:
        (root / "link.md").symlink_to(root / "a.md")
    except OSError:
        pass  # symlinks need privileges on Windows
    entry = {
        "name": "n", "include": ["docs"], "exclude": ["docs/old", "docs/*-js.mdx"],
        "licence": "MIT", "strip_prefix": "docs/", "url_base": "u/", "url_suffix": "",
    }  # fmt: skip
    rows = list(iter_corpus(tmp_path, {"stack": [entry]}, tmp_path, {"stack"}))
    assert [r[1] for r in rows] == ["docs/a.md"]


def test_untitled_page_gets_filename_heading(tmp_path):
    from rtdp.rag.parse import parse_file

    (tmp_path / "some-page.mdx").write_text("plain body\n\n## Sub\nx")
    (tmp_path / "has-h1.md").write_text("# Real\nbody")
    (tmp_path / "titled-one.md").write_text("---\ntitle: T\n---\nbody")
    assert [s.heading_path for s in parse_file(tmp_path / "some-page.mdx", "mdx")] == [
        "Some page",
        "Some page > Sub",
    ]
    assert [s.heading_path for s in parse_file(tmp_path / "has-h1.md", "md")] == ["Real"]
    assert [s.heading_path for s in parse_file(tmp_path / "titled-one.md", "md")] == ["T"]


def test_aim_markup_headings_survive_header_drop():
    html = (
        "<body><header><nav><a>Menu</a></nav></header><main><article>"
        '<h1 class="chapter-title">Chapter 1. Foo</h1><h2 class="section-title">Section 1. Bar</h2>'
        '<h4 class="paragraph-title">1-1-1. Baz</h4><p>alpha</p></article></main></body>'
    )
    assert [(s.heading_path, s.text) for s in parse_html(html)] == [
        ("Chapter 1. Foo > Section 1. Bar > 1-1-1. Baz", "alpha")
    ]


def test_cli_docs_index_errors(monkeypatch, tmp_path, capsys):
    from rtdp import cli

    assert cli.main(["docs-index", "fetch", "--build-dir", str(tmp_path), "--only", "bogus"]) == 2

    def boom(*a, **k):
        raise sources.FetchError("git is not installed")

    monkeypatch.setattr(sources, "fetch_repo", boom)
    assert cli.main(["docs-index", "fetch", "--build-dir", str(tmp_path), "--only", "stack"]) == 1
    assert "git is not installed" in capsys.readouterr().err


def test_glob_semantics_star_crosses_slash():
    assert glob_match("src/oss/deepagents/a/b.mdx", ["src/oss/deepagents/*"])
    ex = ["docs/2.0/clients/[!pc]*"]
    assert glob_match("docs/2.0/clients/java/x.md", ex)
    assert not glob_match("docs/2.0/clients/python/x.md", ex)
    assert not glob_match("docs/2.0/clients/c/x.md", ex)


def test_reinclude_wins_over_exclude(tmp_path):
    root = tmp_path / "repos" / "n" / "docs" / "int"
    root.mkdir(parents=True)
    (root / "a.md").write_text("# A\nx")
    (root / "b.md").write_text("# B\nx")
    entry = {
        "name": "n", "include": ["docs"], "exclude": ["docs/int/*"], "reinclude": ["docs/int/a.md"],
        "licence": "MIT", "strip_prefix": "docs/", "url_base": "u/", "url_suffix": "",
    }  # fmt: skip
    rows = list(iter_corpus(tmp_path, {"stack": [entry]}, tmp_path, {"stack"}))
    assert [r[1] for r in rows] == ["docs/int/a.md"]
    pats = sources.sparse_patterns({**entry, "licence_file": "L"})
    assert "!/docs/int/*" not in pats


def test_real_manifest_trim():
    stack = {e["name"]: e for e in sources.load_manifest()["stack"]}
    n_ex = sum(len(stack[k]["exclude"]) for k in ("duckdb", "fastapi", "langchain"))
    assert n_ex == 15 + 4  # 15 trim globs plus the 4 existing langchain excludes
    rein = stack["langchain"]["reinclude"]
    assert len(rein) == 4
    for e in stack.values():
        for r in e.get("reinclude", []):
            assert glob_match(r, e["exclude"]), f"dead reinclude {r}"
        assert set(e.get("exclude_reasons", {})) <= set(e["exclude"])
