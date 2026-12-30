"""The arena's build-time tools (arena/build.py, sea_fog.py, tiles_webp.py) on small synthetic inputs."""

import hashlib
import json
import os
import statistics
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "arena"))

import build  # noqa: E402
import sea_fog  # noqa: E402
import tiles_webp  # noqa: E402

PIL = pytest.importorskip("PIL.Image")


def _png(path: Path, colour=(20, 60, 120)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    PIL.new("RGB", (16, 16), colour).save(path)


# -- the pages ------------------------------------------------------------------------------------


def test_the_page_has_one_h1_and_a_second_fails_the_build():
    page = (ROOT / "arena" / "src" / "index.html").read_text()
    build.check_page(page)  # the real page passes
    with pytest.raises(SystemExit, match="exactly one <h1>"):
        build.check_page(page.replace("</body>", "<h1>Again</h1></body>"))


def test_unknown_paths_get_a_noindex_404_page_without_a_canonical():
    page = (ROOT / "arena" / "src" / "404.html").read_text()
    build.check_not_found(page)  # the real page passes, and build() copies arena/src/ into dist/
    for bad, why in [
        (page.replace('<meta name="robots" content="noindex">', ""), "noindex"),
        (page.replace("</head>", '<link rel="canonical" href="https://realms.dragonhound.dev/"></head>'), "canonical"),
        (page.replace("</head>", "<script>1</script></head>"), "inline script"),
    ]:
        with pytest.raises(SystemExit, match=why):
            build.check_not_found(bad)


def test_the_404_page_links_its_own_stylesheet_from_the_root():
    """dh-tokens.css is variables only, so a 404 page with just that renders as browser defaults on white. Pages serves
    the page at any depth, so the link is root-relative: a relative one 404s under /a/b."""
    page = (ROOT / "arena" / "src" / "404.html").read_text()
    link = '<link rel="stylesheet" href="/not-found.css">'
    assert link in page and (ROOT / "arena" / "src" / "not-found.css").is_file()
    build.check_not_found(page)
    for bad in (page.replace(link, ""), page.replace(link, '<link rel="stylesheet" href="not-found.css">')):
        with pytest.raises(SystemExit, match="not-found.css"):
            build.check_not_found(bad)


def test_not_found_checks_accept_valid_attribute_syntax_variants():
    """rel=canonical and the robots meta are valid with single quotes, no quotes, any case, or reordered attributes.
    A literal rel="canonical" / name="robots" match misses those, so a canonical 404 would ship, or a valid noindex
    would fail the build."""
    page = (ROOT / "arena" / "src" / "404.html").read_text()
    for robots in (
        "<meta name='robots' content='noindex'>",
        "<meta name=robots content=noindex>",
        '<meta content="noindex" name="robots">',
        '<META NAME="Robots" CONTENT="NoIndex">',
        '<meta name="robots" content="nofollow, noindex">',
        '<meta name = "robots" content = "noindex">',
        '<meta name="robots" content="none">',
        '<meta name="robots" content="None">',
    ):
        build.check_not_found(page.replace('<meta name="robots" content="noindex">', robots))
    for link in (
        "<link rel='canonical' href='https://realms.dragonhound.dev/'>",
        "<link rel=canonical href=https://realms.dragonhound.dev/>",
        '<link REL="Canonical" href="https://realms.dragonhound.dev/">',
        '<link rel="icon canonical" href="/favicon.ico">',
        '<link rel = "canonical" href="https://realms.dragonhound.dev/">',
    ):
        with pytest.raises(SystemExit, match="canonical"):
            build.check_not_found(page.replace("</head>", f"{link}</head>"))


@pytest.mark.parametrize(
    "script",
    [
        '<script data-x="1" data-src="a">alert(1)</script>',  # data-src loads nothing
        '<script src="a.js">alert(1)</script>',
        '<script src="">alert(1)</script>',
        "<SCRIPT>alert(1)</SCRIPT>",
    ],
)
def test_an_inline_script_fails_the_build_however_it_is_dressed(script):
    for name, check in (("index.html", build.check_page), ("404.html", build.check_not_found)):
        page = (ROOT / "arena" / "src" / name).read_text()
        check(page.replace("</head>", '<script type="module" src="a.js"></script></head>'))
        with pytest.raises(SystemExit, match="inline"):
            check(page.replace("</head>", f"{script}</head>"))


# -- path names from the manifests -----------------------------------------------------------------


def test_a_style_name_cannot_leave_the_tiles_folder(tmp_path):
    tiles = tmp_path / "tiles"
    tiles.mkdir()
    _png(tmp_path / "outside" / "0" / "0" / "0.png")
    (tiles / "manifest.json").write_text(json.dumps({"styles": [{"name": "../outside"}]}))
    world = tmp_path / "world.json"
    styles = [{"name": "../outside"}]
    world.write_text(json.dumps({"ready_chunks": [[10, 1009, 641]], "chunk_zoom": 10, "styles": styles}))
    region = {"id": "r", "title": "R", "manifest": str(world)}
    skipped = build.world_manifest(region, tiles)
    assert skipped["styles"] == [] and skipped["placeholder"] is True
    manifest = {"ready_chunks": [[10, 1009, 641]], "chunk_zoom": 10, "styles": styles, "labels_url": None}
    with pytest.raises(ValueError, match="style name"):
        build.copy_tiles(tiles, tmp_path / "dist", manifest, ROOT / "data" / "nz_mainland.geojson")


def test_add_sea_refuses_a_style_name_that_leaves_the_dest(tmp_path, monkeypatch):
    dest = tmp_path / "out"
    dest.mkdir()
    monkeypatch.setattr(sea_fog, "sea_sample", lambda *_a, **_k: ("#112233", b"texture"))
    manifest = {"styles": [{"name": "../../../escaped"}]}
    with pytest.raises(ValueError, match="style name"):
        build.add_sea(tmp_path / "tiles", dest, manifest, "tiles/r")
    assert not (tmp_path / "escaped.png").exists()
    assert not (tmp_path.parent / "escaped.png").exists()


def test_copy_tiles_uses_the_validated_style_name_for_every_path(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "HERE", tmp_path / "arena")
    tiles, dest = tmp_path / "tiles", tmp_path / "dist"
    _png(tiles / "safealias" / "10" / "1009" / "641.png")
    (dest / "antique").mkdir(parents=True)
    (dest / "antique" / "keep.txt").write_text("do not delete")
    real = build.safe_name

    def alias(value, **kw):
        real(value, **kw)
        return "safealias" if value == "antique" else value

    monkeypatch.setattr(build, "safe_name", alias)
    manifest = {
        "chunk_zoom": 10,
        "maxzoom": 10,
        "ready_chunks": [],
        "styles": [{"name": "antique"}],
        "labels_url": None,
    }
    build.copy_tiles(tiles, dest, manifest, ROOT / "data" / "nz_mainland.geojson")
    assert (dest / "safealias").is_dir()
    assert (dest / "antique" / "keep.txt").read_text() == "do not delete"


def test_a_region_id_cannot_leave_the_regions_folder(tmp_path, monkeypatch):
    def python_zip(dest, regions):
        dest.mkdir()
        (dest / "z.zip").write_text("")
        return "z.zip"

    region = {**build.load_index()[0], "id": "../escaped"}
    monkeypatch.setattr(build, "load_index", lambda: [region])
    monkeypatch.setattr(build, "add_chat", lambda chat: None)
    monkeypatch.setattr(build, "version_assets", lambda out: None)
    monkeypatch.setattr(build, "copy_pyodide", lambda dest: dest.mkdir() or [])
    monkeypatch.setattr(build, "PYODIDE_CORE", ())
    monkeypatch.setattr(build, "python_zip", python_zip)
    monkeypatch.setattr(build, "headers", lambda: "")
    monkeypatch.setattr(build, "add_fog", lambda out, manifest: None)
    with pytest.raises(ValueError, match="region id"):
        build.build(tmp_path / "dist", use_tiles=False)
    assert not (tmp_path / "dist" / "escaped.json").exists()


def test_add_fog_refuses_a_region_id_that_leaves_the_output_directory(tmp_path):
    out = tmp_path / "sub" / "out"
    out.mkdir(parents=True)
    # `fog-` + `foo/../../../escaped` resolves to `tmp_path / "escaped.webp"`, outside `out`.
    manifest = {"region": {"id": "foo/../../../escaped"}, "bounds": [174.0, -42.0, 176.0, -40.0]}
    escaped = (out / f"fog-{manifest['region']['id']}.webp").resolve()
    assert escaped == (tmp_path / "escaped.webp").resolve()
    before = sorted(tmp_path.rglob("*"))
    with pytest.raises(ValueError, match="region id"):
        build.add_fog(out, manifest)
    assert not escaped.exists()
    assert sorted(tmp_path.rglob("*")) == before


def test_bombadil_run_fails_when_server_never_answers(tmp_path):
    import os
    import shutil
    import subprocess

    arena_dir = tmp_path / "arena"
    (arena_dir / "bombadil").mkdir(parents=True)
    (arena_dir / "dist").mkdir()
    (arena_dir / "dist" / "index.html").write_text("<p>ok</p>")
    (arena_dir / "node_modules" / ".bin").mkdir(parents=True)

    run_sh = arena_dir / "bombadil" / "run.sh"
    shutil.copy2(Path(__file__).resolve().parents[1] / "arena" / "bombadil" / "run.sh", run_sh)

    marker = tmp_path / "bombadil-ran"
    bombadil = arena_dir / "node_modules" / ".bin" / "bombadil"
    bombadil.write_text(f"#!/bin/sh\necho ran > {marker}\nexit 0\n")
    bombadil.chmod(0o755)

    chrome = tmp_path / "chrome"
    chrome.write_text("#!/bin/sh\nexit 0\n")
    chrome.chmod(0o755)

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    # Stub node stays alive without listening so `kill -0` succeeds while curl never gets an answer.
    node_stub = fake_bin / "node"
    node_stub.write_text(f"#!/bin/sh\necho 'server stuck'\nexec {sys.executable} -c 'import time; time.sleep(60)'\n")
    node_stub.chmod(0o755)
    curl_stub = fake_bin / "curl"
    curl_stub.write_text("#!/bin/sh\nexit 7\n")
    curl_stub.chmod(0o755)
    sleep_stub = fake_bin / "sleep"
    sleep_stub.write_text("#!/bin/sh\nexit 0\n")
    sleep_stub.chmod(0o755)

    env = {**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}", "CHROME": str(chrome)}
    done = subprocess.run(["bash", str(run_sh)], env=env, capture_output=True, text=True, timeout=30)
    assert done.returncode == 2, done.stdout + done.stderr
    assert "server stuck" in done.stderr
    assert not marker.exists()


# -- sea_fog ---------------------------------------------------------------------------------------


def test_an_export_with_no_chunks_has_no_sea_sample(tmp_path):
    assert sea_fog.sea_sample(tmp_path, "antique", {"chunk_zoom": 10, "maxzoom": 12, "ready_chunks": []}) is None


@pytest.mark.parametrize("lat", [-90.0, 90.0, -91.0])
def test_mercator_clamps_at_the_poles(lat):
    _, y = sea_fog._merc(0.0, lat)
    assert 0.0 <= y <= 1.0


def test_histogram_median_matches_statistics_median():
    import random

    rng = random.Random(1)
    for n in (1, 2, 7, 100):
        values = [rng.randrange(256) for _ in range(n)]
        counts = [values.count(v) for v in range(256)]
        assert sea_fog._median(counts) == statistics.median(values)


# -- tiles_webp ------------------------------------------------------------------------------------


def test_a_style_with_no_tiles_is_a_clear_error(tmp_path):
    (tmp_path / "antique").mkdir()
    with pytest.raises(FileNotFoundError, match="antique"):
        tiles_webp.export(tmp_path, "antique", tmp_path / "out")


def test_stray_pngs_are_not_tiles(tmp_path):
    _png(tmp_path / "antique" / "10" / "1009" / "641.png")
    _png(tmp_path / "antique" / "legend.png")
    _png(tmp_path / "antique" / "preview" / "a" / "b.png")
    r = tiles_webp.export(tmp_path, "antique", tmp_path / "out")
    assert (r["tiles"], r["minzoom"], r["maxzoom"]) == (1, 10, 10)
    assert [p.relative_to(tmp_path / "out").as_posix() for p in (tmp_path / "out").rglob("*.webp")] == [
        "10/1009/641.webp"
    ]


# -- build -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://cdn.jsdelivr.net/x.whl", "data:,x"])
def test_a_wheel_download_opens_only_http_and_https(monkeypatch, url):
    opened = []
    monkeypatch.setattr(build.urllib.request, "urlopen", lambda *a, **k: opened.append(a))
    with pytest.raises(ValueError, match="non-http"):
        build.download(url)
    assert not opened


def _regions(tmp_path: Path) -> list[dict]:
    regions = []
    for rid in ("north", "south"):
        d = tmp_path / rid
        d.mkdir()
        (d / "outline.geojson").write_text(json.dumps({"region": rid}))  # same file name in both
        (d / "world.json").write_text("{}")
        regions.append({"id": rid, "title": rid, "manifest": str(d / "world.json"), "outline": str(d / "outline.geojson"),
                        "spawns": []})  # fmt: skip
    return regions


def test_each_region_keeps_its_own_outline_in_the_zip(tmp_path):
    regions = _regions(tmp_path)
    name = build.python_zip(tmp_path / "out", regions)
    with zipfile.ZipFile(tmp_path / "out" / name) as z:
        assert len(z.namelist()) == len(set(z.namelist()))
        index = json.loads(z.read("data/regions.json"))["regions"]
        for r in index:
            assert json.loads(z.read(f"data/{r['outline']}")) == {"region": r["id"]}
        assert b"backends" not in z.read("argus_cortex/__init__.py")
        assert b"def safe_join" in z.read("argus_cortex/fs.py")


def test_the_zip_name_depends_on_content_not_timestamps(tmp_path):
    regions = _regions(tmp_path)
    a = build.python_zip(tmp_path / "a", regions)
    os.utime(regions[0]["outline"], (1_000_000_000, 1_000_000_000))
    assert build.python_zip(tmp_path / "b", regions) == a


def test_exactly_the_file_limit_is_allowed(tmp_path, monkeypatch):
    monkeypatch.setattr(tiles_webp, "PAGES_FILES", 3)
    files = []
    for i in range(3):
        files.append(tmp_path / f"{i}.txt")
        files[-1].write_text("x")
    build.check_pages_limits(tmp_path, files)  # 3 of 3: fine
    files.append(tmp_path / "3.txt")
    files[-1].write_text("x")
    with pytest.raises(SystemExit):
        build.check_pages_limits(tmp_path, files)


def test_copying_tiles_again_replaces_the_previous_build(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "HERE", tmp_path / "arena")  # keep the encode cache out of the repo
    tiles, dest = tmp_path / "tiles", tmp_path / "dist"
    _png(tiles / "antique" / "10" / "1009" / "641.png")
    manifest = {
        "chunk_zoom": 10,
        "maxzoom": 10,
        "ready_chunks": [],
        "styles": [{"name": "antique"}],
        "labels_url": None,
    }
    outline = ROOT / "data" / "nz_mainland.geojson"
    first = build.copy_tiles(tiles, dest, manifest, outline)
    (dest / "antique" / "9" / "1" / "1.webp").parent.mkdir(parents=True)
    (dest / "antique" / "9" / "1" / "1.webp").write_bytes(b"stale")
    assert build.copy_tiles(tiles, dest, manifest, outline) == first
    assert not (dest / "antique" / "9").exists()


def test_fog_image_leaves_the_global_rng_alone():
    import random

    random.seed(1)
    want = random.random()
    random.seed(1)
    sea_fog.fog_image([174.0, -42.0, 175.0, -41.0], width=64)
    assert random.random() == want


def test_fog_image_of_a_block_narrower_than_the_feather_is_all_fog():
    png, _, _ = sea_fog.fog_image([174.0, -41.0, 174.01, -40.99], width=64)
    import io

    alpha = PIL.open(io.BytesIO(png)).convert("RGBA").getchannel("A")
    assert alpha.getextrema()[0] > 0  # nowhere fully clear


def test_sea_edges_skip_chunks_of_another_zoom():
    # (8, 1, 0) read as a z10 chunk would face the missing (10, 2, 0) to its east.
    ready = {(10, 0, 0), (8, 1, 0)}
    assert list(sea_fog._sea_edges(ready, 10, (0, 0, 2, 0))) == [((0, 0), "e")]


# -- sea_fill ----------------------------------------------------------------------------------------


def test_push_pull_with_nothing_known_is_the_fallback():
    import sea_fill

    out = sea_fill._push_pull(PIL.new("RGB", (16, 16), (1, 2, 3)), PIL.new("L", (16, 16), 0), fallback=(10, 20, 30))
    assert out.getcolors() == [(256, (10, 20, 30))]


def test_a_one_pixel_ramp_is_its_start():
    import sea_fill

    assert sea_fill._ramp(1, 4, vertical=False).getcolors() == [(4, 255)]
    assert sea_fill._ramp(1, 4, vertical=True).size == (4, 1)


def test_levelling_keeps_the_painted_alpha():
    import sea_fill

    canvas = PIL.new("RGBA", (64, 64), (20, 60, 120, 128))
    mask = PIL.new("L", (64, 64), 0)
    out = sea_fill._level_painted_seams(canvas, mask, set(), (0, 0), 64)
    assert out.getchannel("A").getextrema() == (128, 128)


def _sea_export(root: Path):
    """z0 chunks on a z1 grid: painted at (0, 0), sea at (1, 1), land not baked at (1, 0); (0, 1) baked in this style
    only, so not ready."""
    style = root / "antique"
    for x, y, colour in ((0, 0, (20, 60, 120)), (0, 1, (200, 10, 10))):
        p = style / "1" / str(x) / f"{y}.png"
        p.parent.mkdir(parents=True, exist_ok=True)
        PIL.new("RGB", (256, 256), colour).save(p)
    overview = PIL.new("RGBA", (256, 256), (0, 0, 0, 0))
    overview.paste((200, 10, 10, 255), (0, 128, 128, 256))
    (style / "0" / "0").mkdir(parents=True)
    overview.save(style / "0" / "0" / "0.png")
    return {"minzoom": 0, "maxzoom": 1, "chunk_zoom": 1, "ready_chunks": [[1, 0, 0]]}


def test_push_pull_with_a_few_known_pixels_fills_with_their_colour():
    """One known pixel in 1024² rounds to zero coverage by the coarsest level; the fill must still be its colour."""
    import sea_fill

    mask = PIL.new("L", (1024, 1024), 0)
    mask.putpixel((5, 5), 255)
    out = sea_fill._push_pull(PIL.new("RGB", (1024, 1024), (10, 60, 120)), mask)
    assert out.getpixel((900, 900)) == (10, 60, 120)
    assert all(hi - lo <= 8 for lo, hi in out.getextrema())  # no white blotches near the known pixel


def test_sea_fill_leaves_chunks_that_are_neither_ready_nor_sea_alone(tmp_path):
    import sea_fill

    manifest = _sea_export(tmp_path / "tiles")
    r = sea_fill.fill(tmp_path / "tiles", "antique", manifest, {(1, 1, 1)}, "#143c78", tmp_path / "out")
    z1, src = tmp_path / "out" / "antique" / "1", tmp_path / "tiles" / "antique" / "1"
    assert not (z1 / "1" / "0.png").exists()  # unbaked land: no fake sea
    assert (z1 / "0" / "1.png").read_bytes() == (src / "0" / "1.png").read_bytes()
    assert PIL.open(z1 / "1" / "1.png").convert("RGBA").getchannel("A").getextrema() == (255, 255)
    top = PIL.open(tmp_path / "out" / "antique" / "0" / "0" / "0.png").convert("RGBA")
    assert top.getpixel((64, 192)) == (200, 10, 10, 255)  # as exported
    assert top.getpixel((192, 64))[3] == 0
    assert top.getpixel((64, 64))[3] == top.getpixel((192, 192))[3] == 255
    assert r["tiles_written"] == 3


@pytest.mark.parametrize("out", ["tiles", "link", "tiles/antique"])
def test_sea_fill_refuses_to_write_over_its_source(tmp_path, out):
    import sea_fill

    manifest = _sea_export(tmp_path / "tiles")
    (tmp_path / "link").symlink_to(tmp_path / "tiles")

    def snapshot() -> dict:  # contents and mtimes, not just names: a tile rewritten in place keeps its path
        return {
            p: (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted((tmp_path / "tiles").rglob("*")) if p.is_file()
        }

    before = snapshot()
    with pytest.raises(ValueError, match="overlaps"):
        sea_fill.fill(tmp_path / "tiles", "antique", manifest, {(1, 1, 1)}, "#143c78", tmp_path / out)
    assert snapshot() == before


# -- scripts/zoom_continuity.py ----------------------------------------------------------------------


def test_zoom_continuity_compares_only_pixels_opaque_in_both(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import zoom_continuity

    def tile(z, x, y, im):
        p = tmp_path / str(z) / str(x) / f"{y}.png"
        p.parent.mkdir(parents=True, exist_ok=True)
        im.save(p)

    for x in (0, 1):
        for y in (0, 1):
            tile(1, x, y, PIL.new("RGBA", (256, 256), (20, 60, 120, 255)))
    parent = PIL.new("RGBA", (256, 256), (255, 0, 0, 128))  # a fringe whose colour means nothing
    parent.paste((20, 60, 120, 255), (0, 0, 128, 256))
    tile(0, 0, 0, parent)
    got = zoom_continuity.compare(tmp_path, 0, 1)
    assert (got["pixels"], got["mean_abs_rgb"], got["hist_hellinger"]) == (128 * 256, 0.0, 0.0)
    tile(0, 0, 0, PIL.new("RGBA", (256, 256), (20, 60, 120, 254)))
    assert zoom_continuity.compare(tmp_path, 0, 1) is None


def test_copy_pyodide_can_be_rerun_into_the_same_directory(tmp_path, monkeypatch):
    py = tmp_path / "pyodide"
    py.mkdir()
    (py / "package.json").write_text('{"version": "0.0.0"}')
    for name in build.PYODIDE_CORE:
        (py / name).write_bytes(b"core")
    digest = hashlib.sha256(b"wheel").hexdigest()
    packages = {name: {"file_name": f"{name}.whl", "sha256": digest, "depends": []} for name in build.PACKAGES}
    (py / "pyodide-lock.json").write_text(json.dumps({"packages": packages}))
    cache = tmp_path / "cache"
    cache.mkdir()
    for name in build.PACKAGES:
        (cache / f"{name}.whl").write_bytes(b"wheel")
    monkeypatch.setattr(build, "PYODIDE", py)
    monkeypatch.setattr(build, "CACHE", cache)
    dest = tmp_path / "out"
    assert build.copy_pyodide(dest) == list(build.PACKAGES)
    try:
        again = build.copy_pyodide(dest)
    except OSError as exc:
        pytest.fail(f"copy_pyodide cannot be rerun: {exc}")
    assert again == list(build.PACKAGES)


def test_copy_pyodide_refuses_a_lockfile_name_that_leaves_the_cache(tmp_path, monkeypatch):
    py = tmp_path / "pyodide"
    py.mkdir()
    (py / "package.json").write_text('{"version": "0.0.0"}')
    for name in build.PYODIDE_CORE:
        (py / name).write_bytes(b"core")
    digest = hashlib.sha256(b"wheel").hexdigest()
    packages = {name: {"file_name": f"{name}.whl", "sha256": digest, "depends": []} for name in build.PACKAGES}
    packages[build.PACKAGES[0]]["file_name"] = "../escape.whl"
    (py / "pyodide-lock.json").write_text(json.dumps({"packages": packages}))
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(build, "PYODIDE", py)
    monkeypatch.setattr(build, "CACHE", cache)
    dest = tmp_path / "out"
    with pytest.raises(ValueError, match="wheel file name"):
        build.copy_pyodide(dest)
    assert not (tmp_path / "escape.whl").exists()
    assert not (cache / "escape.whl").exists()


def test_download_refuses_a_redirect_off_http():
    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(302)
            self.send_header("Location", "ftp://evil.example/a.whl")
            self.end_headers()

        def log_message(self, _format: str, *_args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Redirect)
    port = server.server_address[1]
    thread = threading.Thread(target=server.handle_request)
    thread.start()
    try:
        with pytest.raises(ValueError, match="non-http"):
            build.download(f"http://127.0.0.1:{port}/a.whl")
    finally:
        server.server_close()
        thread.join(timeout=5)
    with pytest.raises(ValueError, match="non-http"):
        build.download("file:///etc/passwd")


def test_python_zip_succeeds_when_output_directory_already_exists(tmp_path):
    dest = tmp_path / "py"
    dest.mkdir()
    name = build.python_zip(dest, build.load_index())
    assert name.endswith(".zip")
    assert (dest / name).is_file()
