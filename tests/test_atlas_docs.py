"""Atlas's argus-atlas docs (argus-atlas#34): import at one commit, check against the record, render, and refuse tiles
baked at another commit."""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from argus_cortex.hashing import sha256_hex

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import atlas_docs as ad  # noqa: E402
import build_static as bs  # noqa: E402
from atlas_realms.tiles import bake_summary  # noqa: E402

COMMIT = "a" * 40

README = """<h1>
  <picture><img alt="argus-atlas" src="https://raw.githubusercontent.com/smk762/argus-cortex/dev/logo.svg"></picture>
</h1>

[![PyPI](https://img.shields.io/pypi/v/argus-atlas.svg)](https://pypi.org/project/argus-atlas/)

Bake one map.

![Hero](https://raw.githubusercontent.com/smk762/argus-atlas/main/docs/img/hero.jpg)
![Elsewhere](https://example.org/x.png)

See [the gate](https://github.com/smk762/argus-atlas/blob/main/docs/alignment-gate.md#when-it-fails),
[chunks](docs/chunks-and-mosaic.md), [the first bake](docs/your-first-bake.md), [the tenant](gpu-tenant.yaml),
[Realms](https://realms.dragonhound.dev) and [OSM](https://www.openstreetmap.org/copyright). <script>x()</script>

## Install

## Install
"""
DOCS = {
    "README.md": README,
    "docs/chunks-and-mosaic.md": "# Chunks\n\n## One chunk\n\n![seam](img/seam.png)\n\n## Place names\n\n[up](#one-chunk)\n",
    "docs/alignment-gate.md": "# The alignment gate\n\n## When it fails\n",
    "docs/cli.md": "# CLI\n\n## `argus-atlas dem`\n\n## `argus-atlas osm`\n",
    "docs/your-first-bake.md": "# First bake on a host\n",
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def atlas(tmp_path: Path) -> Path:
    """A tiny argus-atlas repository: the four docs, two images, and the runbook that is never imported."""
    repo = tmp_path / "argus-atlas"
    for path, text in DOCS.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
    (repo / "docs/img").mkdir()
    (repo / "docs/img/hero.jpg").write_bytes(b"jpeg")
    (repo / "docs/img/seam.png").write_bytes(b"png")
    _git(repo.parent, "init", "-q", str(repo))
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "docs")
    return repo


@pytest.fixture
def vendor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    out = tmp_path / "vendor"
    monkeypatch.setattr(ad, "VENDOR", out)
    monkeypatch.setattr(ad, "RECORD", out / "sync.json")
    monkeypatch.setattr(ad, "atlas_version", lambda repo, commit: "0.3.1.dev41+gabc1234")  # offline
    monkeypatch.delenv("OPSEC_DENYLIST", raising=False)
    monkeypatch.setattr(ad, "DENYLIST_FILE", tmp_path / "no-denylist")  # a local .opsec-denylist never leaks in
    return out


# --- import and record ----------------------------------------------------------------------------------------


def test_import_copies_the_docs_and_their_images_at_one_commit(atlas: Path, vendor: Path) -> None:
    record = ad.import_docs(atlas, "HEAD")
    commit = _git(atlas, "rev-parse", "HEAD")
    assert record["atlas"] == {"repo": ad.REPO, "commit": commit, "version": "0.3.1.dev41+gabc1234", "ref": "HEAD"}
    assert set(record["files"]) == {d.path for d in ad.DOCS} | {"docs/img/hero.jpg", "docs/img/seam.png"}
    assert "docs/your-first-bake.md" not in record["files"] and not (vendor / "your-first-bake.md").exists()
    assert (vendor / "overview.md").read_text() == README  # copied unchanged: the record hashes upstream bytes
    assert ad.load_record(vendor) == record

    (atlas / "README.md").write_text("changed in the working tree, not committed")
    assert ad.import_docs(atlas, commit)["files"]["README.md"] == record["files"]["README.md"]  # git show, not the tree


def test_import_refuses_a_doc_that_fails_the_opsec_gate(atlas: Path, vendor: Path, monkeypatch) -> None:
    (atlas / "docs/cli.md").write_text("# CLI\n\nComfyUI on http://192.168.200.20:8188\n")
    _git(atlas, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qam", "leak")
    with pytest.raises(
        ad.DocsError, match=r"docs/cli.md at \w{7} fails the opsec gate: .*private IPv4: '192.168.200.20'"
    ):
        ad.import_docs(atlas, "HEAD")
    assert not vendor.exists()  # nothing written

    _git(atlas, "-c", "user.name=t", "-c", "user.email=t@example.com", "revert", "--no-edit", "HEAD")
    monkeypatch.setenv("OPSEC_DENYLIST", "Bake one map")
    with pytest.raises(ad.DocsError, match="an OPSEC_DENYLIST term"):
        ad.import_docs(atlas, "HEAD")
    assert not vendor.exists()

    (atlas / "docs/cli.md").write_text("# CLI\n\nComfyUI on http://ExampleHost:8188\n")  # a fake machine name
    _git(atlas, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qam", "host")
    monkeypatch.setenv("OPSEC_DENYLIST", "examplehost")
    with pytest.raises(ad.DocsError, match="fails the opsec gate: .*an OPSEC_DENYLIST term") as refused:
        ad.import_docs(atlas, "HEAD")
    assert "examplehost" not in str(refused.value).lower()  # never echo a secret term


# --- the deny list: private names from OPSEC_DENYLIST or the untracked file, never from git -------------------------

# Obviously fake names: the real ones live only in the secret.
FAKE_TERMS = "examplehost, Other-Box"


def test_the_denylist_matches_whole_words_case_insensitively(vendor: Path, monkeypatch) -> None:
    monkeypatch.setenv("OPSEC_DENYLIST", FAKE_TERMS)
    for text in ("ssh examplehost", "http://EXAMPLEHOST:8188/", "on ExampleHost.", "via other-box today"):
        assert ad.opsec_findings(text) == ["an OPSEC_DENYLIST term"], text
    for text in ("examplehosts", "myexamplehost", "examplehost_2", "other-boxes", "another-box"):
        assert ad.opsec_findings(text) == [], text  # a term inside a longer word is not that name


def test_the_denylist_also_reads_the_untracked_file(vendor: Path, tmp_path: Path, monkeypatch) -> None:
    file = tmp_path / ".opsec-denylist"
    file.write_text("examplehost\nOther-Box\n")
    monkeypatch.setattr(ad, "DENYLIST_FILE", file)
    assert ad.denylist_terms() == ["examplehost", "Other-Box"]
    monkeypatch.setenv("OPSEC_DENYLIST", "envhost")
    assert ad.denylist_terms() == ["envhost", "examplehost", "Other-Box"]
    assert ad.opsec_findings("envhost and other-box") == ["an OPSEC_DENYLIST term"] * 2
    assert ad.opsec_findings("envhost, ENVHOST, envhost") == ["an OPSEC_DENYLIST term"]  # one per term, not per hit


def test_without_a_denylist_the_name_check_is_skipped_once_and_the_rest_still_runs(
    vendor: Path, monkeypatch, capsys
) -> None:
    monkeypatch.setattr(ad, "_denylist_notice_given", False)
    assert ad.opsec_findings("ssh examplehost") == []
    assert ad.opsec_findings("examplehost at 10.0.0.5") == ["private IPv4: '10.0.0.5'"]
    assert capsys.readouterr().err.count("OPSEC_DENYLIST is not configured") == 1


def test_the_denylist_file_is_never_committed() -> None:
    root = Path(__file__).resolve().parent.parent
    ignored = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", ".opsec-denylist"], check=False)
    assert ignored.returncode == 0


def test_the_record_catches_an_edited_extra_or_forbidden_file(atlas: Path, vendor: Path) -> None:
    record = ad.import_docs(atlas, "HEAD")
    (vendor / "cli.md").write_text("edited by hand")
    with pytest.raises(ad.DocsError, match="cli.md differs from its record"):
        ad.load_record(vendor)
    ad.import_docs(atlas, "HEAD")
    (vendor / "your-first-bake.md").write_text("# no")
    with pytest.raises(ad.DocsError, match="doesn't name: your-first-bake.md"):
        ad.load_record(vendor)
    (vendor / "your-first-bake.md").unlink()
    (vendor / "img").mkdir(exist_ok=True)
    (vendor / "img" / "stray.png").write_bytes(b"\x89PNG")  # an image dropped in by hand, or left by an older import
    with pytest.raises(ad.DocsError, match="doesn't name: img/stray.png"):
        ad.load_record(vendor)
    (vendor / "img" / "stray.png").unlink()
    ad.load_record(vendor)
    record["files"]["docs/your-first-bake.md"] = {"as": "cli.md", "sha256": record["files"]["docs/cli.md"]["sha256"]}
    (vendor / "sync.json").write_text(json.dumps(record))
    with pytest.raises(ad.DocsError, match="never imported"):
        ad.load_record(vendor)


def test_a_failed_import_leaves_the_previous_one_whole(atlas: Path, vendor: Path, monkeypatch) -> None:
    first = ad.import_docs(atlas, "HEAD")
    before = {p.relative_to(vendor): p.read_bytes() for p in vendor.rglob("*") if p.is_file()}
    # The second import brings other content, so a part-written vendor dir can't pass for the old one.
    (atlas / "README.md").write_text(README + "\nA new paragraph.\n")
    _git(atlas, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qam", "docs: more")
    calls, real = [], ad.sha256_hex

    def fail_on_third(data: bytes) -> str:
        calls.append(data)
        if len(calls) == 3:
            raise OSError("disk full")
        return real(data)

    monkeypatch.setattr(ad, "sha256_hex", fail_on_third)
    with pytest.raises(OSError, match="disk full"):
        ad.import_docs(atlas, "HEAD")
    assert {p.relative_to(vendor): p.read_bytes() for p in vendor.rglob("*") if p.is_file()} == before
    assert sorted(p.name for p in vendor.parent.iterdir() if p.name.startswith(".")) == []  # no half-written copy
    assert ad.load_record(vendor)["atlas"]["commit"] == first["atlas"]["commit"]


def test_a_failed_swap_puts_the_previous_import_back(atlas: Path, vendor: Path, monkeypatch) -> None:
    ad.import_docs(atlas, "HEAD")
    before = {p.relative_to(vendor): p.read_bytes() for p in vendor.rglob("*") if p.is_file()}
    real = Path.rename

    def refuse_the_new_copy(self: Path, target):
        if self.name.endswith(".new"):
            raise OSError("cross-device link")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", refuse_the_new_copy)
    with pytest.raises(OSError, match="cross-device"):
        ad.import_docs(atlas, "HEAD")
    assert {p.relative_to(vendor): p.read_bytes() for p in vendor.rglob("*") if p.is_file()} == before
    assert sorted(p.name for p in vendor.parent.iterdir() if p.name.startswith(".")) == []


# --- render ---------------------------------------------------------------------------------------------------


def test_render_rewrites_links_images_and_headings(atlas: Path, vendor: Path) -> None:
    record = ad.import_docs(atlas, "HEAD")
    commit = record["atlas"]["commit"]
    r = ad.render(record, vendor)
    html = r.html
    assert "picture" not in html and "shields.io" not in html and "example.org" not in html
    assert "<script>" not in html and "&lt;script&gt;" in html  # raw HTML is never passed through
    assert 'src="/docs/img/hero.jpg"' in html and 'src="/docs/img/seam.png"' in html
    assert 'href="#alignment-gate-when-it-fails"' in html and 'href="#chunks-and-mosaic"' in html
    assert 'href="#chunks-and-mosaic-one-chunk"' in html  # an in-doc anchor gets its doc's prefix
    first_bake = f'href="https://github.com/smk762/argus-atlas/blob/{commit}/docs/your-first-bake.md"'
    assert first_bake in html and f"blob/{commit}/gpu-tenant.yaml" in html  # pinned, never "main"
    assert '<a href="https://realms.dragonhound.dev">Realms</a>' in html  # the family opens in this tab
    osm = '<a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OSM'
    assert osm + ad.NEW_TAB + "</a>" in html
    assert 'id="overview-install"' in html and 'id="overview-install-1"' in html  # unique ids
    assert '<h3 id="chunks-and-mosaic-one-chunk">' in html  # levels shift under the page's own h1
    assert {"overview", "cli", "cli-argus-atlas-dem", "alignment-gate"} <= r.anchors
    linked = set(re.findall(r'href="#([^"]+)"', html))
    assert linked <= r.anchors, linked - r.anchors


def test_the_page_names_the_build_and_links_it(atlas: Path, vendor: Path) -> None:
    record = ad.import_docs(atlas, "HEAD")
    commit = record["atlas"]["commit"]
    out = ad.page(record, ad.render(record, vendor), "<nav>strip</nav>")
    assert "0.3.1.dev41+gabc1234" in out and f"<code>{commit[:7]}</code>" in out
    assert (
        f'href="https://github.com/smk762/argus-atlas/tree/{commit}" target="_blank" rel="noopener noreferrer"' in out
    )
    assert f'href="{ad.PYPI}"' in out  # a dev build: the project page
    assert ad.pypi_url("0.4.0") == f"{ad.PYPI}0.4.0/" and ad.pypi_url("0.4.0rc1") == f"{ad.PYPI}0.4.0rc1/"
    assert not bs.INLINE_SCRIPT.search(out) and not bs.INLINE_STYLE.search(out)
    # Served at /docs/ (smk762/argus-realms#10): root-absolute assets, so /docs without the slash renders the same.
    assert '<link rel="canonical" href="https://atlas.dragonhound.dev/docs/">' in out
    assert 'href="/docs/docs.css"' in out and 'src="/vendor/dh/dh-theme.js"' in out and '<a href="/">' in out


def test_the_committed_docs_render_with_every_panel_link() -> None:
    record = ad.load_record()
    rendered = ad.render(record)
    links = bs.docs_links(rendered.anchors)
    assert set(links) == set(bs.DOC_LINKS)
    assert all(href.startswith("docs/#") for href in links.values())  # from index.html at /, to /docs/
    assert (Path(bs.ROOT) / "site" / "docs" / "docs.css").is_file()
    for doc in ad.DOCS:
        assert doc.path in record["files"]
    assert not set(record["files"]) & ad.NEVER_IMPORT


def test_a_missing_panel_anchor_fails_the_build() -> None:
    with pytest.raises(SystemExit, match="#cli-argus-atlas-osm"):
        bs.docs_links({a for a in bs.DOC_LINKS.values() if a != "cli-argus-atlas-osm"})


# --- the sync rule --------------------------------------------------------------------------------------------


def test_tiles_from_another_build_are_refused() -> None:
    record = {"atlas": {"commit": COMMIT, "version": "0.3.1.dev41+gaaaaaaa"}}
    same = {"version": "0.3.1.dev41+gaaaaaaaaa.d20261117", "commit": COMMIT}  # a dirty build of the same commit
    ad.check_bakes(record, {"iceland/antique": [same]})
    with pytest.raises(ad.DocsError, match=r"iceland/tolkien: baked at argus-atlas bbbbbbb"):
        ad.check_bakes(
            record, {"iceland/antique": [same], "iceland/tolkien": [{"version": "0.3.0", "commit": "b" * 40}]}
        )
    with pytest.raises(ad.DocsError, match=r"recorded no commit \(before 0.4\)"):
        ad.check_bakes(record, {"reunion/antique": [{}]})
    with pytest.raises(ad.DocsError, match="version 0.3.2 at the docs' commit"):
        ad.check_bakes(record, {"reunion/antique": [{"version": "0.3.2", "commit": COMMIT}]})


def test_the_export_summarises_each_styles_bakes() -> None:
    def job(seed: int, gen: dict | None, labels: bool = False) -> dict:
        return {
            "chunk": {"z": 7, "x": 57, "y": seed, "size": 1024, "margin": 128},
            "sources": [{"key": "copernicus-glo30"}, {"key": "openstreetmap"}],
            "labels": {"count": 1} if labels else None,
            "bake": {
                "params": {
                    "recipe": "antique",
                    "preset": "antique",
                    "denoise": 0.6,
                    "steps": 30,
                    "cfg": 6.0,
                    "seed": seed,
                },
                "checkpoint": {"name": "juggernautXL.safetensors"},
                "lora": None,
                "aligned": True,
                "generator": gen,
            },
        }

    gen = {"version": "0.3.1.dev41+gaaaaaaa", "commit": COMMIT}
    s = bake_summary([job(31, gen, labels=True), job(32, gen)])
    assert (s["recipe"], s["preset"], s["denoise"], s["steps"], s["cfg"]) == (
        ["antique"],
        ["antique"],
        [0.6],
        [30],
        [6.0],
    )
    assert s["seeds"] == [31, 32] and s["chunks"] == 2 and s["aligned"] is True
    assert s["chunk"] == {"zoom": [7], "size": [1024], "margin": [128]}
    assert s["commands"] == ["dem", "osm", "chunk", "labels"]
    assert s["atlas"] == [gen] and s["lora"] == []
    old = bake_summary([{**job(31, None), "sources": None}])  # a bake from before argus-atlas 0.4
    assert old["atlas"] == [] and old["commands"] == ["chunk"]


def test_the_record_refuses_a_doc_outside_the_allowlist_or_vendored_elsewhere(atlas: Path, vendor: Path) -> None:
    record = ad.import_docs(atlas, "HEAD")
    (vendor / "secret.md").write_text("# Not vetted\n")
    unvetted = {
        **record,
        "files": {**record["files"], "docs/secret.md": {"as": "secret.md", "sha256": sha256_hex(b"# Not vetted\n")}},
    }
    (vendor / "sync.json").write_text(json.dumps(unvetted))
    with pytest.raises(ad.DocsError, match="not in DOCS"):
        ad.load_record(vendor)
    (vendor / "secret.md").unlink()
    outside = vendor.parent / "outside.md"
    outside.write_text("x")
    moved = json.loads(json.dumps(record))
    moved["files"]["docs/cli.md"] = {"as": "../outside.md", "sha256": sha256_hex(b"x")}
    (vendor / "sync.json").write_text(json.dumps(moved))
    with pytest.raises(ad.DocsError, match="vendors docs/cli.md as '../outside.md'"):
        ad.load_record(vendor)


def test_heading_ids_are_unique_across_docs(atlas: Path, vendor: Path, monkeypatch) -> None:
    """Doc `a` heading "B C" and doc `a-b` heading "C" would both be `a-b-c`; a heading can't take a doc's own id."""
    docs = [ad.Doc("a", "docs/a.md", "A"), ad.Doc("a-b", "docs/a-b.md", "A B"), ad.Doc("a-b-c", "docs/c.md", "C")]
    texts = {
        "docs/a.md": "# A\n\n## B C\n\n## B\n\n[to C](a-b.md#c)\n",
        "docs/a-b.md": "Intro\n\n## C\n\n[mine](#c)\n",
        "docs/c.md": "## Last\n",
    }
    for path, text in texts.items():
        (vendor / path.removeprefix("docs/")).parent.mkdir(parents=True, exist_ok=True)
        (vendor / path.removeprefix("docs/")).write_text(text)
    monkeypatch.setattr(ad, "DOCS", docs)
    record = {"atlas": {"commit": COMMIT}, "files": {d.path: {"as": d.path.removeprefix("docs/")} for d in docs}}
    html = ad.render(record, vendor).html
    ids = re.findall(r' id="([^"]+)"', html)
    assert len(ids) == len(set(ids)), ids
    assert "a-b" in ids and "a-b-c" in ids  # the docs keep their own ids
    mine = re.search(r'<h3 id="([^"]+)">C</h3>', html).group(1)
    assert mine != "a-b-c" and html.count(f'href="#{mine}"') == 2  # both links reach doc a-b's "C"


def test_a_github_url_cannot_climb_out_of_the_repo() -> None:
    blob = f"{ad.GITHUB}/blob/dev"
    assert ad.repo_path(f"{blob}/docs/cli.md", "README.md") == "docs/cli.md"
    assert ad.repo_path(f"{blob}/docs/../README.md", "README.md") == "README.md"
    for climb in (f"{blob}/../../x", f"{blob}/docs/../../x", f"https://raw.githubusercontent.com/{ad.REPO}/dev/../x"):
        assert ad.repo_path(climb, "README.md") is None, climb


def test_links_to_a_docs_title_and_its_namesakes_land_as_on_github(atlas: Path, vendor: Path, monkeypatch) -> None:
    """GitHub: the H1 "Guide" is #guide and a later "Guide" heading #guide-1. Here the title carries the doc's id."""
    docs = [ad.Doc("g", "docs/g.md", "Guide")]
    vendor.mkdir(parents=True, exist_ok=True)
    (vendor / "g.md").write_text("# Guide\n\n[top](#guide) [again](#guide-1)\n\n## Guide\n")
    monkeypatch.setattr(ad, "DOCS", docs)
    record = {"atlas": {"commit": COMMIT}, "files": {"docs/g.md": {"as": "g.md"}}}
    html = ad.render(record, vendor).html
    # GitHub's later "Guide" is #guide-1. On this page the title carries the doc id, and every other heading is
    # `<doc>-<github-anchor>`, so the namesake is #g-guide-1. Check those tags themselves: a bare href substring can
    # match the H1 id or other markup, and tying the h3 id to whatever href is present passes if both are wrong.
    assert '<h2 id="g">Guide</h2>' in html, html
    assert '<h3 id="g-guide-1">Guide</h3>' in html, html
    assert '<a href="#g">top</a>' in html, html  # rewritten from #guide
    assert '<a href="#g-guide-1">again</a>' in html, html  # rewritten from #guide-1


def test_heading_slugs_and_toc_use_rendered_text_not_raw_markdown(vendor: Path, monkeypatch) -> None:
    """GitHub builds heading anchors from rendered text, stripping link targets, emphasis markers and entities."""
    docs = [ad.Doc("g", "docs/g.md", "Guide"), ad.Doc("other", "docs/other.md", "Other")]
    vendor.mkdir(parents=True, exist_ok=True)
    (vendor / "g.md").write_text(
        "# *The* [Guide](https://example.org)\n\n"
        "[top](#the-guide) [jump](#chunks--tiles) [cli](#argus-atlas-cli)\n\n"
        "## [Chunks](other.md) &amp; *tiles*\n\n"
        "## `argus-atlas` **CLI**\n"
    )
    (vendor / "other.md").write_text("# Other\n\n[see](g.md#chunks--tiles)\n")
    monkeypatch.setattr(ad, "DOCS", docs)
    record = {
        "atlas": {"commit": COMMIT, "version": "0.3.1"},
        "files": {"docs/g.md": {"as": "g.md"}, "docs/other.md": {"as": "other.md"}},
    }
    rendered = ad.render(record, vendor)
    assert "g-chunks--tiles" in rendered.anchors
    assert "g-argus-atlas-cli" in rendered.anchors
    assert 'href="#g"' in rendered.html
    assert rendered.html.count('href="#g-chunks--tiles"') == 2
    assert 'href="#g-argus-atlas-cli"' in rendered.html
    linked = set(re.findall(r'href="#([^"]+)"', rendered.html))
    assert linked <= rendered.anchors, linked - rendered.anchors
    assert rendered.toc[0] == (
        "g",
        "Guide",
        [("g-chunks--tiles", "Chunks & tiles"), ("g-argus-atlas-cli", "argus-atlas CLI")],
    )
    page_html = ad.page(record, rendered, "<nav>strip</nav>")
    assert '<a href="#g-chunks--tiles">Chunks &amp; tiles</a>' in page_html
    assert '<a href="#g-argus-atlas-cli">argus-atlas CLI</a>' in page_html


def test_a_setext_title_is_not_doubled(atlas: Path, vendor: Path) -> None:
    (atlas / "docs/cli.md").write_text("CLI\n===\n\n## `argus-atlas dem`\n")
    _git(atlas, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qam", "setext")
    html = ad.render(ad.import_docs(atlas, "HEAD"), vendor).html
    assert html.count('id="cli"') == 1


def test_realms_own_docs_and_bake_plans_pass_the_opsec_gate() -> None:
    """The bake plans run on the GPU host but read its layout from the environment: no host paths, host names or LAN
    addresses are committed, in them or in this repo's own docs. The imported docs/atlas/ are checked against their
    record above. The one address allowed is the GitHub noreply commit identity docs/deploy.md asks for."""
    root = Path(__file__).resolve().parent.parent
    tracked = subprocess.run(["git", "-C", str(root), "ls-files"], check=True, capture_output=True, text=True).stdout
    paths = [
        p
        for p in tracked.split()
        if p.startswith("bakes/") or (p.endswith(".md") and not p.startswith(("docs/atlas/", "site/vendor/")))
    ]
    assert "bakes/cook-strait.sh" in paths and "README.md" in paths
    found = {
        p: hits
        for p in paths
        if (hits := [f for f in ad.opsec_findings((root / p).read_text()) if "users.noreply.github.com" not in f])
    }
    assert found == {}


# --- images are gated, links classified and escaped -----------------------------------------------------------


def _png_with_text(key: str, value: str) -> bytes:
    import io

    from PIL import Image, PngImagePlugin

    info = PngImagePlugin.PngInfo()
    info.add_text(key, value, zip=True)  # compressed (zTXt): not in the raw bytes
    buf = io.BytesIO()
    Image.new("RGB", (2, 2)).save(buf, "PNG", pnginfo=info)
    return buf.getvalue()


def test_an_image_whose_metadata_fails_the_opsec_gate_is_refused(atlas: Path, vendor: Path) -> None:
    (atlas / "docs/img/seam.png").write_bytes(_png_with_text("Source", "saved from /home/someone/bakes"))
    _git(atlas, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qam", "leaky image")
    with pytest.raises(ad.DocsError, match=r"docs/img/seam.png at \w{7} fails the opsec gate \(its metadata\)"):
        ad.import_docs(atlas, "HEAD")
    assert not vendor.exists()


def test_a_vendored_image_is_gated_on_check_too(atlas: Path, vendor: Path) -> None:
    record = ad.import_docs(atlas, "HEAD")
    leaky = b"png 192.168.1.20"
    (vendor / "img/seam.png").write_bytes(leaky)
    record["files"]["docs/img/seam.png"]["sha256"] = sha256_hex(leaky)
    (vendor / "sync.json").write_text(json.dumps(record))
    with pytest.raises(ad.DocsError, match="docs/atlas/img/seam.png fails the opsec gate"):
        ad.load_record(vendor)


def test_the_family_is_matched_as_a_dns_name() -> None:
    assert ad._family("Dragonhound.dev") and ad._family("API.DRAGONHOUND.DEV") and ad._family("dragonhound.dev.")
    assert not ad._family("evildragonhound.dev") and not ad._family("dragonhound.dev.evil")


def test_a_protocol_relative_link_opens_off_site(atlas: Path, vendor: Path) -> None:
    (atlas / "docs/cli.md").write_text(
        "# CLI\n\n[mirror](//mirror.example.org/cli) and [home](//realms.dragonhound.dev)\n"
    )
    _git(atlas, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qam", "links")
    out = ad.render(ad.import_docs(atlas, "HEAD"), vendor).html
    assert '<a href="//mirror.example.org/cli" target="_blank" rel="noopener noreferrer">mirror' + ad.NEW_TAB in out
    assert '<a href="//realms.dragonhound.dev">home</a>' in out


def test_an_external_link_escapes_its_text_and_takes_only_https() -> None:
    out = ad.external("https://pypi.org/?a=1&b=2", "<b>argus</b> & co")
    assert 'href="https://pypi.org/?a=1&amp;b=2"' in out and ">&lt;b&gt;argus&lt;/b&gt; &amp; co<" in out
    for bad in ("javascript:alert(1)", "data:text/html,x", "http://pypi.org/"):
        with pytest.raises(ValueError, match="not an https link"):
            ad.external(bad, "x")


def test_no_child_process_is_waited_on_for_ever(monkeypatch, tmp_path):
    """A stalled uvx download or a git lock ends the import with an error instead of hanging it."""
    waits = []

    def run(cmd, **kw):
        waits.append((cmd[0], kw.get("timeout")))
        return subprocess.CompletedProcess(cmd, 0, stdout="0.5.0\n" if kw.get("text") else b"")

    monkeypatch.setattr(ad.subprocess, "run", run)
    assert ad.atlas_version(tmp_path, "a" * 40) == "0.5.0"
    assert [c for c, _ in waits] == ["git", "uvx", "git"]
    assert all(t for _, t in waits), waits
