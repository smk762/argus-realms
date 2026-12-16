"""make tiles must not ship a previous export when an area has no bake."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_a_missing_area_bake_fails_instead_of_keeping_the_previous_export() -> None:
    text = (ROOT / "Makefile").read_text()
    recipe = text.split("tiles:  ##", 1)[1].split("\n# Atlas", 1)[0]
    assert "keeping var/tiles-areas" not in recipe
    assert "exit 1" in recipe
    assert "TILES_ALLOW_MISSING" in recipe
    assert "removed var/tiles-areas" in recipe
