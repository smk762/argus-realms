"""merge_labels skips bad remote GeoJSON instead of aborting the merge."""

import importlib
import importlib.util
import sys
import types

import pytest

# remote.py imports bake_summary from tiles, and tiles imports Pillow. The merge itself does not.
_saved_tiles = sys.modules.get("atlas_realms.tiles")
_stub = types.ModuleType("atlas_realms.tiles")
_stub.bake_summary = lambda *_a, **_k: {}
sys.modules["atlas_realms.tiles"] = _stub

import atlas_realms.remote as remote  # noqa: E402

merge_labels = remote.merge_labels

if _saved_tiles is not None:
    sys.modules["atlas_realms.tiles"] = _saved_tiles
else:
    sys.modules.pop("atlas_realms.tiles", None)
# The stub only stands in when tiles is not installed. If the module is present, a failed
# import must surface: swallowing it would leave merge_labels bound to the stub.
if importlib.util.find_spec("atlas_realms.tiles") is not None:
    importlib.import_module("atlas_realms.tiles")
    importlib.reload(remote)
    merge_labels = remote.merge_labels


def test_labels_merge_skips_a_non_dict_collection_or_feature():
    try:
        merged = merge_labels(
            [
                None,
                "nope",
                {
                    "features": [
                        None,
                        "skip",
                        {
                            "properties": {"name": "Bay"},
                            "geometry": {"type": "Point", "coordinates": [5.0, 6.0]},
                        },
                    ]
                },
            ]
        )
    except (AttributeError, TypeError) as exc:
        pytest.fail(f"labels merge breaks on a non-dict collection or feature: {exc}")
    assert [f["properties"]["name"] for f in merged["features"]] == ["Bay"]


def test_labels_merge_skips_a_non_dict_geometry():
    try:
        merged = merge_labels(
            [
                {
                    "features": [
                        {"properties": {"name": "Bad"}, "geometry": "Point"},
                        {"properties": {"name": "Also"}, "geometry": [1.0, 2.0]},
                        {
                            "properties": {"name": "Bay"},
                            "geometry": {"type": "Point", "coordinates": [5.0, 6.0]},
                        },
                    ]
                }
            ]
        )
    except (AttributeError, TypeError) as exc:
        pytest.fail(f"labels merge breaks on a non-dict geometry: {exc}")
    assert [f["properties"]["name"] for f in merged["features"]] == ["Bay"]


def test_labels_merge_keeps_an_unhashable_name():
    try:
        merged = merge_labels(
            [
                {
                    "features": [
                        {
                            "properties": {"name": ["Denham", "denham"]},
                            "geometry": {"type": "Point", "coordinates": [1.0, 2.0]},
                        },
                        {
                            "properties": {"name": "Bay"},
                            "geometry": {"type": "Point", "coordinates": [5.0, 6.0]},
                        },
                    ]
                }
            ]
        )
    except TypeError as exc:
        pytest.fail(f"labels merge breaks on an unhashable name: {exc}")
    assert [f["properties"]["name"] for f in merged["features"]] == [["Denham", "denham"], "Bay"]
