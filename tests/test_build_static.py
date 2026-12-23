"""scripts/build_static.py: the _headers rules, the CSP's inline-script guard and the checks run before dist/ is wiped."""

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import build_static as bs  # noqa: E402


def _rules(headers: str) -> list[tuple[str, list[str]]]:
    rules: list[tuple[str, list[str]]] = []
    for line in headers.splitlines():
        if line and not line.startswith(" "):
            rules.append((line, []))
        elif line.strip():
            rules[-1][1].append(line.split(":", 1)[0].strip())
    return rules


def _matches(pattern: str, path: str) -> bool:
    """Cloudflare Pages' _headers matching: `*` is a greedy splat over any characters, slashes included."""
    return re.fullmatch(".*".join(map(re.escape, pattern.split("*"))), path) is not None


@pytest.mark.parametrize(
    ("path", "max_age"),
    [
        ("/tiles/areas.json", "max-age=300"),
        ("/tiles/empty.png", "max-age=86400"),
        ("/tiles/cook-strait/antique/12/4031/2560.png", "max-age=86400"),
        ("/tiles/cook-strait/labels.geojson", "max-age=86400"),
    ],
)
def test_one_cache_control_per_path(path: str, max_age: str) -> None:
    setting = [p for p, names in _rules(bs.HEADERS) if _matches(p, path) and "Cache-Control" in names]
    assert len(setting) == 1, setting  # Pages would join two into one comma-separated header
    block = bs.HEADERS.split(setting[0] + "\n", 1)[1]
    assert max_age in block.split("\n/", 1)[0]


def test_an_inline_script_on_any_page_fails_the_build() -> None:
    bs.security_headers("<p>ok</p>", "<p>docs</p>")
    with pytest.raises(SystemExit, match="docs page"):
        bs.security_headers("<p>ok</p>", "<script>x()</script>")


def _tree(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def test_an_area_without_public_styles_or_no_areas_fails_before_anything_is_written(tmp_path: Path) -> None:
    record = {"atlas": {"commit": "a" * 40, "version": "0.3.1"}}
    before = _tree(tmp_path)
    with pytest.raises(SystemExit, match="no areas"):
        bs.check_sync(tmp_path, record, [])
    assert _tree(tmp_path) == before
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "manifest.json").write_text(json.dumps({"styles": [{"name": "antique", "patron_only": True}]}))
    before = _tree(tmp_path)
    with pytest.raises(SystemExit, match="x: no public styles"):
        bs.check_sync(tmp_path, record, [{"id": "x"}])
    assert _tree(tmp_path) == before


ROOT = Path(__file__).resolve().parent.parent
PAGES = ["site/index.html", "web/index.html", "arena/src/index.html"]
EXTERNAL = re.compile(r"<(script|link)\b[^>]*?\b(?:src|href)=\"(https?:)?//[^\"]*\"[^>]*>", re.S)


@pytest.mark.parametrize("page", PAGES)
def test_every_off_origin_script_or_stylesheet_has_sri(page: str) -> None:
    """A script or stylesheet from a CDN is checked against its hash, so a changed copy there never runs."""
    text = (ROOT / page).read_text()
    scan = getattr(bs, "off_origin_without_integrity", None)
    if scan is None:
        missing = []
        for m in EXTERNAL.finditer(text):
            tag = m.group(0)
            loads = m.group(1) == "script" or re.search(r"\brel=\"(stylesheet|preload|modulepreload)\"", tag)
            if loads and "integrity=" not in tag:
                missing.append(tag)
    else:
        missing = scan(text)
    assert not missing, f"{page}: add integrity= (and crossorigin) to:\n" + "\n".join(missing)


def test_a_single_quoted_or_bare_stylesheet_rel_is_not_skipped() -> None:
    scan = getattr(bs, "off_origin_without_integrity", None)
    assert scan is not None, "a single-quoted or bare stylesheet rel is skipped"
    quoted = "<link rel='stylesheet' href='https://cdn.example/a.css'>"
    bare = "<link rel=stylesheet href=https://cdn.example/a.css>"
    checked = "<link rel='stylesheet' href='https://cdn.example/a.css' integrity='sha256-abc'>"
    assert scan(quoted) == [quoted]
    assert scan(bare) == [bare]
    assert scan(checked) == []
    assert scan("<link rel='preconnect' href='https://cdn.example'>") == []


@pytest.mark.parametrize("value", ["", " ", "sha256-", "md5-abc=", "abc"])
def test_an_empty_or_malformed_integrity_is_no_protection(value: str) -> None:
    script = f'<script src="https://cdn.example/x.js" integrity="{value}"></script>'
    assert bs.off_origin_without_integrity(script) == [script.removesuffix("</script>")]
    for good in ("sha256-abc=", "sha384-a+/b", "md5-abc= sha512-abc=="):
        assert bs.off_origin_without_integrity(script.replace(f'"{value}"', f'"{good}"')) == []


def test_a_remote_area_needs_no_export_and_its_tile_server_joins_connect_src(tmp_path: Path) -> None:
    record = {"atlas": {"commit": "a" * 40, "version": "0.3.1"}}
    aus = next(a for a in bs.AREA_INFO if a.get("remote"))
    with pytest.raises(SystemExit, match="no areas"):  # still: something must be published
        bs.check_sync(tmp_path, record, [])
    bs.check_sync(tmp_path, record, [aus])  # no manifest under tmp_path, and not held to the docs' build
    entry = bs.remote_entry(aus, record, {"mosaic": "/docs/#x"})
    assert entry["remote"] == aus["remote"] and "styles" not in entry  # those come from its manifest at run time
    origin = bs.origin(aus["remote"])
    csp = bs.security_headers("<p>ok</p>", tile_origins=(origin,))
    assert f"connect-src 'self' {bs.BASEMAP} {origin};" in csp
    assert "https://tiles.not-this-area.example" not in csp


def test_connect_src_lists_only_the_tile_origins_it_was_given() -> None:
    given = "https://tiles.example.test"
    csp = bs.security_headers("<p>ok</p>", tile_origins=(given,))
    assert f"connect-src 'self' {bs.BASEMAP} {given};" in csp
    assert bs.REMOTE_TILES not in csp


@pytest.mark.parametrize(
    "url", ["http://tiles.example.org/aus", "https://tiles.example.org'/x", "javascript:alert(1)", "//x/aus"]
)
def test_remote_tiles_must_be_https_or_a_local_worker(url: str) -> None:
    with pytest.raises(SystemExit):
        bs.origin(url)
    assert bs.origin("http://127.0.0.1:8787/aus") == "http://127.0.0.1:8787"


def test_a_style_that_mixes_in_chunks_of_an_unknown_build_is_refused(tmp_path: Path) -> None:
    from atlas_realms.tiles import bake_summary

    commit = "a" * 40
    record = {"atlas": {"commit": commit, "version": "0.4.1"}}
    known = {"bake": {"params": {}}, "generator": {"version": "0.4.1", "commit": commit}}
    manifest = tmp_path / "x" / "manifest.json"
    manifest.parent.mkdir()

    def check(jobs: list[dict]) -> None:
        manifest.write_text(json.dumps({"styles": [{"name": "antique", "bake": bake_summary(jobs)}]}))
        bs.check_sync(tmp_path, record, [{"id": "x"}])

    check([known])
    with pytest.raises(SystemExit, match="recorded no commit"):
        check([known, {"bake": {"params": {}}}])
