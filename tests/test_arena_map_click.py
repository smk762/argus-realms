"""arena/src/app.js: a region switch builds a new map, which must still fold the phone sheet on click."""

import re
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


def _without_comments(js: str) -> str:
    """`js` with its comments removed. Strings and regex literals are matched too, so a `//` or a quote inside
    one is left alone. A `/` starts a regex only where a value can't have just ended; after `)` it is division."""
    string = r""""(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`"""
    regex = r"(?:(?<![^\s(,=:\[!&|?{};+*%<>~^-])|(?<=return))/(?![/*\s])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/"
    token = rf"(?P<comment>//[^\n]*|/\*(?s:.*?)\*/)|{string}|{regex}"
    return re.sub(token, lambda m: "" if m["comment"] else m[0], js)


def _wired_on_each_new_map(init: str, show: str) -> bool:
    init, show = _without_comments(init), _without_comments(show)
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
    wired_init = 'function initMap() {\n  map.on("click", foldPhoneOnMapClick);\n}'
    wired_show = "async function showRegion(id) {\n  await initMap();\n}"
    assert _wired_on_each_new_map(wired_init, wired_show)
    assert not _wired_on_each_new_map(wired_init.replace("  map.on", "  // map.on"), wired_show)
    assert not _wired_on_each_new_map(wired_init, wired_show.replace("await initMap();", "/* await initMap() */"))
    for literal in ('s.replace(/"/g, "")', "x = /`/;", "return /[/']+/.test(s);"):
        assert _without_comments(f"{literal} // gone") == f"{literal} "
    assert _without_comments("a = b / 2; // c / d") == "a = b / 2; "
    src = Path(__file__).read_text()
    assert "foldPhoneOnMapClick" + '" in init or' not in src
