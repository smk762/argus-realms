"""arena/build.py: style names stay under the tiles dir, and the chat network build has a timeout."""

import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "arena"))

import build  # noqa: E402


def test_world_manifest_does_not_treat_a_parent_directory_as_a_style(tmp_path, monkeypatch):
    """A style name from the world or tiles manifest is one path segment under the tiles dir."""
    root = tmp_path / "repo"
    tiles = tmp_path / "tiles"
    (tmp_path / "secret").mkdir()
    tiles.mkdir()
    root.mkdir()
    (root / "world.json").write_text(
        json.dumps(
            {
                "styles": [{"name": "../secret", "patron_only": False}],
                "ready_chunks": [[10, 1006, 639]],
            }
        )
    )
    (tiles / "manifest.json").write_text(json.dumps({"styles": [{"name": "../secret"}]}))
    # atlas_realms.tiles imports Pillow; the join under test does not need the real bounds.
    tiles_mod = types.ModuleType("atlas_realms.tiles")
    tiles_mod.chunks_bounds = lambda _chunks: [0.0, 0.0, 1.0, 1.0]
    monkeypatch.setitem(sys.modules, "atlas_realms.tiles", tiles_mod)
    monkeypatch.setattr(build, "ROOT", root)
    manifest = build.world_manifest(
        {"id": "x", "title": "X", "manifest": "world.json", "spawns": []},
        tiles,
    )
    assert manifest["styles"] == []
    assert manifest["placeholder"] is True


def test_the_chat_network_build_is_waited_on_with_a_timeout(tmp_path, monkeypatch):
    import subprocess

    seen: dict = {}

    def run(cmd, **kw):
        seen.update(kw)
        if "timeout" not in kw:
            raise AssertionError("the chat network build waits forever")

        class Result:
            returncode = 0
            stdout = ""
            stderr = ""

        return Result()

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(build.shutil, "which", lambda _name: "/usr/bin/node")
    chat = tmp_path / "chat"
    chat.mkdir()
    build.add_chat(chat)
    assert seen["timeout"] == 60
