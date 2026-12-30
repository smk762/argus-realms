"""arena/src/app.js: a region switch builds a new map, which must still fold the phone sheet on click."""

from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "arena" / "src" / "app.js"

# Keywords after which `/` starts a regex literal rather than division.
_REGEX_AFTER = frozenset(
    {
        "return",
        "case",
        "throw",
        "else",
        "do",
        "typeof",
        "void",
        "delete",
        "in",
        "of",
        "instanceof",
        "yield",
        "await",
        "new",
        "extends",
        "debugger",
    }
)


def function_source(src: str, header: str) -> str:
    start = src.index(header)
    depth = 0
    for i in range(src.index("{", start), len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[start : i + 1]
    raise ValueError(f"unbalanced {header!r}")


def _without_comments(js: str) -> str:
    """`js` with its comments removed. Strings, template literals and regex literals are preserved so a `//` or
    quote inside one is left alone. Comments are checked before regexes, and a `/` after a value (identifier,
    number, `)`, `]`, string) is always division even across whitespace."""
    out: list[str] = []
    i, n = 0, len(js)
    last = "op"  # "value" => a following `/` is division; otherwise it may start a regex
    while i < n:
        c = js[i]
        if c == "/" and i + 1 < n and js[i + 1] == "/":
            i += 2
            while i < n and js[i] != "\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and js[i + 1] == "*":
            i += 2
            while i + 1 < n and not (js[i] == "*" and js[i + 1] == "/"):
                i += 1
            i = min(i + 2, n)
            continue
        if c == "/" and last == "op":
            start = i
            i += 1
            in_class = False
            while i < n and js[i] != "\n":
                if js[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if js[i] == "[" and not in_class:
                    in_class = True
                elif js[i] == "]" and in_class:
                    in_class = False
                elif js[i] == "/" and not in_class:
                    i += 1
                    break
                i += 1
            out.append(js[start:i])
            last = "value"
            continue
        if c in "'\"":
            start = i
            quote = c
            i += 1
            while i < n:
                if js[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if js[i] == quote:
                    i += 1
                    break
                i += 1
            out.append(js[start:i])
            last = "value"
            continue
        if c == "`":
            start = i
            i += 1
            while i < n:
                if js[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if js[i] == "`":
                    i += 1
                    break
                i += 1
            out.append(js[start:i])
            last = "value"
            continue
        if c.isspace():
            out.append(c)
            i += 1
            continue
        if c.isalpha() or c in "_$":
            j = i + 1
            while j < n and (js[j].isalnum() or js[j] in "_$"):
                j += 1
            word = js[i:j]
            out.append(word)
            last = "op" if word in _REGEX_AFTER else "value"
            i = j
            continue
        if c.isdigit() or (c == "." and i + 1 < n and js[i + 1].isdigit()):
            j = i + 1
            while j < n and (js[j].isalnum() or js[j] in "._"):
                j += 1
            out.append(js[i:j])
            last = "value"
            i = j
            continue
        out.append(c)
        last = "value" if c in ")]" else "op"
        i += 1
    return "".join(out)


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
    assert _without_comments("total /2 // note") == "total /2 "
    assert _without_comments("a /b/c // note") == "a /b/c "
    src = Path(__file__).read_text()
    assert "foldPhoneOnMapClick" + '" in init or' not in src
