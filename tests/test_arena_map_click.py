"""arena/src/app.js: a region switch builds a new map, which must still fold the phone sheet on click."""

from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "arena" / "src" / "app.js"


def function_source(src: str, header: str) -> str:
    start = src.index(header)
    depth = 0
    for i in range(src.index("{", start), len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[start : i + 1]
    raise ValueError(f"unbalanced {header!r}")


def _wired_on_each_new_map(init: str, show: str) -> bool:
    return 'map.on("click", foldPhoneOnMapClick)' in init and "await initMap()" in show


def test_every_new_map_folds_the_phone_sheet_on_click():
    src = APP.read_text()
    init = function_source(src, "function initMap() {")
    show = function_source(src, "async function showRegion(id) {")
    assert _wired_on_each_new_map(init, show), (
        "showRegion rebuilds the map, so the phone sheet click handler must be registered on each new map"
    )


def test_one_wiring_point_is_not_enough():
    """The old check passed when only initMap or only showRegion named a handler."""
    init_only = 'function initMap() {\n  map.on("click", foldPhoneOnMapClick);\n}'
    show_without_rebuild = "async function showRegion(id) {\n  wirePhone();\n}"
    assert not _wired_on_each_new_map(init_only, show_without_rebuild)
    src = Path(__file__).read_text()
    assert "foldPhoneOnMapClick" + '" in init or' not in src
