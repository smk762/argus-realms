"""make tiles must not ship a previous export when an area has no bake."""

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_a_missing_area_bake_fails_instead_of_keeping_the_previous_export() -> None:
    text = (ROOT / "Makefile").read_text()
    recipe = text.split("tiles:  ##", 1)[1].split("\n# Atlas", 1)[0]
    assert "keeping var/tiles-areas" not in recipe
    assert "exit 1" in recipe
    assert "TILES_ALLOW_MISSING" in recipe
    assert "removed var/tiles-areas" in recipe


def _find_make() -> str | None:
    found = shutil.which("make")
    if found:
        return found
    for candidate in ("/usr/bin/make", "/bin/make", "/usr/local/bin/make", "/usr/bin/gmake"):
        if Path(candidate).is_file():
            return candidate
    return None


def _make(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    make = _find_make()
    if make is None:
        pytest.skip("make is not installed")
    cmd = [make, "-f", str(ROOT / "Makefile"), *args]
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)


def _exports_bakes(stdout: str) -> bool:
    """True when a dry-run invokes the tile bake, even if the module name is the last token on the line."""
    return re.search(r"atlas_realms\.tiles\b", stdout) is not None


def _previous_export(tmp_path: Path) -> Path:
    old = tmp_path / "var" / "tiles-areas" / "iceland"
    old.mkdir(parents=True)
    return old


def test_a_missing_bake_stops_make_with_its_message(tmp_path: Path) -> None:
    old = _previous_export(tmp_path)
    r = _make(tmp_path, "tiles", "AREAS=iceland")
    assert r.returncode != 0
    assert "\ntiles: no bake in var/maps/areas/iceland\n" in "\n" + r.stderr  # the message, not a shell syntax error
    assert old.exists()


def test_allow_missing_removes_the_previous_export_and_continues(tmp_path: Path) -> None:
    old = _previous_export(tmp_path)
    r = _make(tmp_path, "tiles", "AREAS=iceland", "TILES_ALLOW_MISSING=1")
    assert r.returncode == 0, r.stderr
    assert not old.exists()


def test_the_deploy_builds_the_fetched_tiles_without_exporting_bakes(tmp_path: Path) -> None:
    workflow = (ROOT / ".github" / "workflows" / "pages.yml").read_text()
    runs = re.findall(r"run: make ([^#\n]+)", workflow)
    assert [t.strip() for t in runs if t.startswith(("tiles", "static"))] == ["tiles-fetch", "static-build"]
    for targets in runs:
        r = _make(tmp_path, "-n", *targets.split())
        assert r.returncode == 0, r.stderr
        assert not _exports_bakes(r.stdout)
        assert "no bake in" not in r.stdout


def test_preview_needs_only_cook_strait(tmp_path: Path) -> None:
    """The README's solo arena: no other area's bake is asked for, and fetched tiles do without any bake."""

    def preview() -> subprocess.CompletedProcess:
        return _make(tmp_path, "preview", "UV=@echo uv")

    r = preview()
    assert r.returncode != 0 and "no bake in var/maps/areas/cook-strait" in r.stderr

    (tmp_path / "var" / "maps" / "areas" / "cook-strait").mkdir(parents=True)
    r = preview()
    assert r.returncode == 0, r.stderr
    assert r.stdout.index("atlas_realms.tiles") < r.stdout.index("atlas_realms.api")
    assert "iceland" not in r.stdout + r.stderr

    # A local export is made again each time, so a bake that has gone on since is picked up.
    tiles = tmp_path / "var" / "tiles-areas" / "cook-strait"
    tiles.mkdir(parents=True)
    (tiles / "manifest.json").write_text("{}")
    assert "atlas_realms.tiles" in preview().stdout

    # A downloaded set stays as it is: the bake may have only just started.
    (tiles / ".fetched").write_text("tiles-abc")
    r = preview()
    assert r.returncode == 0, r.stderr
    assert "atlas_realms.api" in r.stdout and "atlas_realms.tiles" not in r.stdout

    # The mark alone, left by `rm -rf cook-strait/*`, is not a tile set.
    (tiles / "manifest.json").unlink()
    assert "atlas_realms.tiles" in preview().stdout


def _bake_dry_run(tmp_path: Path) -> str:
    """What `make -n` prints when the bake is the last token. GNU make echoes the recipe line unchanged."""
    make = _find_make()
    if make is None:
        pytest.skip("make is not installed")
    makefile = tmp_path / "Makefile"
    makefile.write_text(".PHONY: export-tiles\nexport-tiles:\n\tpython -m atlas_realms.tiles\n")
    r = subprocess.run(
        [make, "--no-print-directory", "-f", str(makefile), "-n", "export-tiles"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_a_missing_make_skips_the_dry_run_instead_of_inventing_output(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(sys.modules[__name__], "_find_make", lambda: None)
    with pytest.raises(pytest.skip.Exception, match="make is not installed"):
        _bake_dry_run(tmp_path)


def test_a_bake_command_that_ends_the_line_is_still_forbidden(tmp_path: Path) -> None:
    """A dry-run with no arguments has no trailing space, which the old substring guard required."""
    stdout = _bake_dry_run(tmp_path)
    assert "atlas_realms.tiles " not in stdout
    assert stdout.rstrip().endswith("atlas_realms.tiles")
    assert _exports_bakes(stdout)
    assert not _exports_bakes("python -m atlas_realms.tiles_worker\n")
