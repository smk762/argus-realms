"""scripts/tiles_release.py: what goes into the public archive, and what a build refuses."""

import hashlib
import io
import json
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import tiles_release as tr  # noqa: E402

AREAS = sorted({Path(r["tiles"]).name for r in tr.regions()})


def _tiles(root: Path) -> Path:
    for area in AREAS:
        for style in ("antique", "secret"):
            f = root / area / style / "8" / "1" / "2.png"
            f.parent.mkdir(parents=True)
            f.write_bytes(f"{area}{style}".encode())
        styles = [{"name": "antique", "patron_only": False}, {"name": "secret", "patron_only": True}]
        (root / area / "labels.geojson").write_text("{}")
        (root / area / "manifest.json").write_text(json.dumps({"styles": styles, "labels_url": "x"}))
    return root


def _packed(tmp_path: Path) -> tuple[Path, dict, Path]:
    tiles, lock = _tiles(tmp_path / "in"), tmp_path / "lock.json"
    record = tr.pack(AREAS, tiles, tmp_path / "out", lock)
    return tmp_path / "out" / record["asset"], record, lock


def test_a_patron_only_style_never_reaches_the_public_archive(tmp_path):
    archive, _, _ = _packed(tmp_path)
    with tarfile.open(archive) as tar:
        assert not [n for n in tar.getnames() if "secret" in n]
        for area in AREAS:
            styles = json.load(tar.extractfile(f"{area}/manifest.json"))["styles"]
            assert [s["name"] for s in styles] == ["antique"]


def test_the_archive_names_no_owner_and_is_reproducible(tmp_path):
    archive, record, _ = _packed(tmp_path)
    again = tr.pack(AREAS, tmp_path / "in", tmp_path / "out2", tmp_path / "lock2.json")
    assert again == record
    with tarfile.open(archive) as tar:
        assert {(m.uname, m.uid, m.mtime) for m in tar.getmembers()} == {("", 0, 0)}


def test_fetch_restores_the_packed_set(tmp_path):
    archive, _, lock = _packed(tmp_path)
    tr.fetch(AREAS, tmp_path / "restored", lock, archive.parent)
    for area in AREAS:
        assert (
            tmp_path / "restored" / area / "antique" / "8" / "1" / "2.png"
        ).read_bytes() == f"{area}antique".encode()


def test_a_fetched_set_is_marked_until_an_export_replaces_it(tmp_path):
    from atlas_realms.tiles import FETCHED, export

    archive, record, lock = _packed(tmp_path)
    tr.fetch(AREAS, tmp_path / "restored", lock, archive.parent)
    marks = [tmp_path / "restored" / area / FETCHED for area in AREAS]
    assert [m.read_text().strip() for m in marks] == [record["tag"]] * len(AREAS)
    (tmp_path / "maps").mkdir()
    export(tmp_path / "maps", marks[0].parent)
    assert not marks[0].exists() and marks[1].exists()


def test_fetch_marks_a_set_that_is_already_there_only_when_it_is_the_published_one(tmp_path, monkeypatch):
    """Tiles copied from another machine have no mark, so `make preview` would export a bake over them."""
    _, record, lock = _packed(tmp_path)
    monkeypatch.setattr(tr.urllib.request, "urlopen", lambda *a, **k: pytest.fail("nothing to download"))
    tiles = tmp_path / "in"  # the export itself, patron-only style and all
    marks = [tiles / area / ".fetched" for area in AREAS]

    changed = tiles / AREAS[0] / "antique" / "8" / "1" / "2.png"
    published = changed.read_bytes()
    changed.write_bytes(b"another bake")
    with pytest.raises(SystemExit, match="move it aside"):
        tr.fetch(AREAS, tiles, lock, tmp_path / "cache")
    changed.unlink()  # a copy that was cut short
    with pytest.raises(SystemExit, match="move it aside"):
        tr.fetch(AREAS, tiles, lock, tmp_path / "cache")
    assert not any(m.exists() for m in marks)

    changed.write_bytes(published)
    tr.fetch(AREAS, tiles, lock, tmp_path / "cache")
    assert [m.read_text().strip() for m in marks] == [record["tag"]] * len(AREAS)


def test_a_missing_area_directory_does_not_leave_earlier_areas_marked(tmp_path):
    """fetch unpacks then marks. An archive missing a later area must not leave the earlier ones marked."""
    assert len(AREAS) >= 2
    cache = tmp_path / "cache"
    cache.mkdir()
    archive = cache / "tiles-partial.tar"
    with tarfile.open(archive, "w") as tar:
        src = tmp_path / "manifest.json"
        src.write_text("{}")
        tar.add(src, arcname=f"{AREAS[0]}/manifest.json")
    record = {
        "tag": "tiles-partial",
        "asset": archive.name,
        "sha256": tr._sha256(archive),
        "bytes": archive.stat().st_size,
        "areas": AREAS,
    }
    lock = tmp_path / "lock.json"
    lock.write_text(json.dumps(record))
    tiles = tmp_path / "restored"
    with pytest.raises(FileNotFoundError):
        tr.fetch(AREAS, tiles, lock, cache)
    assert list(tiles.rglob(".fetched")) == []


def test_a_failed_mark_write_does_not_leave_earlier_areas_marked(tmp_path):
    """A later .fetched path that cannot be written must roll back marks already written."""
    assert len(AREAS) >= 2
    tiles = tmp_path / "tiles"
    for area in AREAS:
        (tiles / area).mkdir(parents=True)
    (tiles / AREAS[1] / ".fetched").mkdir()
    record = {"tag": "tiles-partial", "areas": AREAS}
    with pytest.raises(OSError):
        tr._mark(record, tiles)
    assert not (tiles / AREAS[0] / ".fetched").exists()


def test_a_changed_archive_is_refused(tmp_path):
    archive, _, lock = _packed(tmp_path)
    data = bytearray(archive.read_bytes())
    data[600] ^= 1
    archive.write_bytes(data)
    with pytest.raises(SystemExit, match="does not match"):
        tr.fetch(AREAS, tmp_path / "restored", lock, archive.parent)
    assert not (tmp_path / "restored").exists()


def test_an_interrupted_download_leaves_nothing_in_the_cache(tmp_path, monkeypatch):
    archive, _, lock = _packed(tmp_path)
    data = archive.read_bytes()
    cache = tmp_path / "cache"

    class Dropped:
        def __init__(self, cut: int | None):
            self.left, self.cut = data, cut

        def read(self, n=-1):
            if self.cut is not None and len(data) - len(self.left) >= self.cut:
                raise ConnectionResetError("dropped")
            n = len(self.left) if n < 0 else min(n, 1024)
            chunk, self.left = self.left[:n], self.left[n:]
            return chunk

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(tr.urllib.request, "urlopen", lambda url, timeout: Dropped(cut=4096))
    with pytest.raises(ConnectionResetError):
        tr.fetch(AREAS, tmp_path / "restored", lock, cache)
    assert list(cache.iterdir()) == []  # no truncated archive for the next run to trust
    monkeypatch.setattr(tr.urllib.request, "urlopen", lambda url, timeout: Dropped(cut=None))
    tr.fetch(AREAS, tmp_path / "restored", lock, cache)
    assert [p.name for p in cache.iterdir()] == [archive.name]


def test_a_bad_download_never_takes_the_cache_name(tmp_path, monkeypatch):
    archive, _, lock = _packed(tmp_path)
    cache = tmp_path / "cache"

    class Body:
        def __init__(self) -> None:
            self.left = b"not-the-archive"

        def read(self, n: int = -1) -> bytes:
            if n < 0 or n > len(self.left):
                n = len(self.left)
            chunk, self.left = self.left[:n], self.left[n:]
            return chunk

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    monkeypatch.setattr(tr.urllib.request, "urlopen", lambda *_a, **_k: Body())
    promoted: list[str] = []
    real = Path.replace

    def spy(self: Path, target: Path) -> Path:
        promoted.append(Path(target).name)
        return real(self, target)

    monkeypatch.setattr(Path, "replace", spy)
    with pytest.raises(SystemExit, match="does not match"):
        tr.fetch(AREAS, tmp_path / "restored", lock, cache)
    assert promoted == []
    assert list(cache.glob("*")) == []


def test_a_download_opens_only_http_and_https(tmp_path, monkeypatch):
    _, _, lock = _packed(tmp_path)
    opened = []
    monkeypatch.setattr(tr.urllib.request, "urlopen", lambda *a, **k: opened.append(a))
    monkeypatch.setattr(tr, "RELEASES", "file:///etc/passwd")
    with pytest.raises(SystemExit, match="non-http"):
        tr.fetch(AREAS, tmp_path / "restored", lock, tmp_path / "cache")
    assert not opened


def test_a_missing_area_or_region_is_refused(tmp_path):
    archive, _, lock = _packed(tmp_path)
    with pytest.raises(SystemExit, match="no tiles for: atlantis"):
        tr.fetch([*AREAS, "atlantis"], tmp_path / "restored", lock, archive.parent)
    with pytest.raises(SystemExit, match="arena regions with no tiles"):
        tr.pack(AREAS[:1], tmp_path / "in", tmp_path / "out", tmp_path / "lock.json")


def test_two_sets_are_never_mixed(tmp_path):
    archive, _, lock = _packed(tmp_path)
    (tmp_path / "restored" / AREAS[0]).mkdir(parents=True)
    with pytest.raises(SystemExit, match="already holds"):
        tr.fetch(AREAS, tmp_path / "restored", lock, archive.parent)


def _arena(dist: Path, skip: str = "", placeholder: bool | None = False, extra: str = "") -> Path:
    (dist / "regions").mkdir(parents=True)
    for r in tr.regions():
        styles = json.loads((tr.ROOT / r["manifest"]).read_text())["styles"]
        built = {"styles": styles + ([{"name": extra}] if extra else [])}
        if placeholder is not None:
            built["placeholder"] = placeholder
        (dist / "regions" / f"{r['id']}.json").write_text(json.dumps(built))
        for s in styles:
            f = dist / "tiles" / r["id"] / s["name"] / "8" / "1" / "2.webp"
            f.parent.mkdir(parents=True)
            if s["name"] != skip:
                f.write_bytes(b"x")
    return dist


def test_a_partly_painted_arena_is_refused(tmp_path):
    tr.check_arena(_arena(tmp_path / "full"))
    with pytest.raises(SystemExit, match="antique"):
        tr.check_arena(_arena(tmp_path / "partial", skip="antique"))
    with pytest.raises(SystemExit, match="all tiles"):
        tr.check_arena(_arena(tmp_path / "placeholder", placeholder=True))


@pytest.mark.parametrize("placeholder", [False, None])
def test_a_listed_but_unpainted_style_is_refused_with_or_without_the_placeholder_key(tmp_path, placeholder):
    with pytest.raises(SystemExit, match="listed but not painted: unpainted"):
        tr.check_arena(_arena(tmp_path / "arena", placeholder=placeholder, extra="unpainted"))


def test_the_hasher_is_an_append_only_sink():
    """A seek-and-rewrite must not change the digest: tarfile would otherwise hash header patches twice."""
    h = tr._Hasher()
    assert h.seekable() is False
    assert h.write(b"abc") == 3
    with pytest.raises(io.UnsupportedOperation):
        h.seek(0)
    h.writelines([b"de", b"f"])
    assert h.tell() == 6
    assert h.sha.hexdigest() == hashlib.sha256(b"abcdef").hexdigest()
    assert h.size == 6


def test_the_hasher_is_a_non_seekable_sink_and_matches_the_bytes_written():
    payload = b"tile-bytes" * 100
    sink = tr._Hasher()
    assert sink.seekable() is False
    with pytest.raises(Exception, match="seek|Unsupported"):
        sink.seek(0)
    assert sink.write(payload) == len(payload)
    sink.writelines([b"abc", memoryview(b"de")])
    assert sink.tell() == len(payload) + 5
    digest = sink.sha.hexdigest()
    again = tr._Hasher()
    again.write(payload + b"abcde")
    assert again.sha.hexdigest() == digest
    assert again.size == sink.size


def test_an_area_name_cannot_leave_the_tiles_directory(tmp_path):
    """The lock's `areas` list is the way in: fetch joins each name onto the tiles directory."""
    archive, record, lock = _packed(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    record["areas"] = [*record["areas"], "../outside"]
    lock.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="area"):
        tr.fetch(AREAS, tmp_path / "restored", lock, archive.parent)
    assert not (outside / ".fetched").exists()
    with pytest.raises(ValueError, match="area"):
        tr._write_archive(["../outside"], tmp_path / "in", io.BytesIO())


def test_a_tile_set_tag_is_never_the_version(tmp_path):
    raw = tomllib.loads((tr.ROOT / "pyproject.toml").read_text())["tool"]["hatch"]["version"]["raw-options"]

    def git(*args: str) -> str:
        who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
        done = subprocess.run(["git", *who, *args], cwd=tmp_path, check=True, capture_output=True, text=True)
        return done.stdout

    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "release")
    git("tag", "v0.1.0")
    git("commit", "-q", "--allow-empty", "-m", "tiles")
    git("tag", "tiles-92459a0f79b0")
    assert git(*raw["git_describe_command"][1:]).startswith("v0.1.0-1-g")


@pytest.mark.parametrize("asset", ["../tiles.tar", "/abs/tiles.tar", "a/tiles.tar", "..", "", ".hidden.tar", 7])
def test_an_asset_name_cannot_leave_the_cache(tmp_path, monkeypatch, asset):
    archive, record, lock = _packed(tmp_path)
    lock.write_text(json.dumps({**record, "asset": asset}))
    monkeypatch.setattr(tr.urllib.request, "urlopen", lambda *a, **k: pytest.fail("downloaded"))
    with pytest.raises(SystemExit, match="not a plain file name"):
        tr.fetch(AREAS, tmp_path / "restored", lock, archive.parent)


def test_mark_rollback_restores_preexisting_markers_and_unlinks_new_ones(tmp_path):
    tiles = tmp_path / "tiles"
    for name in ("a", "b", "c"):
        (tiles / name).mkdir(parents=True)
    existing = tiles / "a" / ".fetched"
    existing.write_text("old-tag\n")
    # Making the third area's marker a directory triggers a real OSError partway through _mark.
    (tiles / "c" / ".fetched").mkdir()

    with pytest.raises(OSError):
        tr._mark({"tag": "new-tag", "areas": ["a", "b", "c"]}, tiles)

    assert existing.read_text() == "old-tag\n"
    assert not (tiles / "b" / ".fetched").exists()
    assert (tiles / "c" / ".fetched").is_dir()
