"""A hidden row inside #ctx must stay hidden.

`#ctx div { display: flex }` is an author rule of specificity (1, 0, 1). That beats
the user-agent `[hidden] { display: none }` rule, so a context-menu row marked
hidden still renders. The stylesheet is the one the arena serves at /style.css.
"""

import re
import signal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from atlas_realms.api import create_app


class El:
    def __init__(self, tag: str, id: str | None, attrs: frozenset[str], parent: "El | None") -> None:
        self.tag = tag
        self.id = id
        self.attrs = attrs
        self.parent = parent


def _strip_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def _matching_brace(css: str, open_at: int) -> int:
    depth = 0
    for i in range(open_at, len(css)):
        if css[i] == "{":
            depth += 1
        elif css[i] == "}":
            depth -= 1
            if depth == 0:
                return i
    raise ValueError("unbalanced brace in style.css")


def _style_rules(css: str):
    css = _strip_comments(css)
    i, n = 0, len(css)
    while i < n:
        while i < n and css[i].isspace():
            i += 1
        if i >= n:
            break
        if css[i] == "@":
            semi, brace = css.find(";", i), css.find("{", i)
            if brace == -1 or (semi != -1 and semi < brace):
                i = semi + 1 if semi != -1 else n
                continue
            end = _matching_brace(css, brace)
            yield from _style_rules(css[brace + 1 : end])
            i = end + 1
            continue
        brace = css.find("{", i)
        if brace == -1:
            break
        end = _matching_brace(css, brace)
        yield css[i:brace].strip(), css[brace + 1 : end]
        i = end + 1


def _top_level(selector: str) -> list[bool]:
    """For each character, whether it sits outside every (), [] and quoted string."""
    out, depth, quote, escaped = [], 0, "", False
    for ch in selector:
        out.append(not quote and not escaped and depth == 0 and ch not in "([\"'")
        if escaped:
            escaped = False
        elif ch == "\\":
            escaped = True
        elif quote:
            quote = "" if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
    return out


def _split_selectors(selector: str) -> list[str]:
    parts, start = [], 0
    for i, top in enumerate(_top_level(selector)):
        if top and selector[i] == ",":
            parts.append(selector[start:i].strip())
            start = i + 1
    parts.append(selector[start:].strip())
    return [p for p in parts if p]


def _compounds(selector: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    buf: list[str] = []
    combinator = ""
    for ch, top in zip(selector, _top_level(selector), strict=True):
        if top and (ch.isspace() or ch in ">+~"):
            compound = "".join(buf).strip()
            if compound:
                tokens.append((combinator, compound))
                buf, combinator = [], " "
            if ch in ">+~":
                combinator = ch
            continue
        buf.append(ch)
    compound = "".join(buf).strip()
    if compound:
        tokens.append((combinator, compound))
    return tokens


def _match_attr(attr: str, el: El) -> bool:
    name, _, _rest = attr.partition("=")
    if _rest:
        return False  # the row under test has no valued attributes
    return name.strip() in el.attrs


def _matches(selector: str, el: El) -> bool:
    parts = _compounds(selector)
    if not parts:
        return False
    idx = len(parts) - 1
    node: El | None = el
    if not _match_compound(parts[idx][1], node):
        return False
    while idx > 0:
        comb = parts[idx][0]
        idx -= 1
        compound = parts[idx][1]
        if comb == ">":
            node = node.parent
            if node is None or not _match_compound(compound, node):
                return False
        elif comb == " ":
            node = node.parent
            while node is not None and not _match_compound(compound, node):
                node = node.parent
            if node is None:
                return False
        else:
            return False
    return True


def _match_compound(compound: str, el: El) -> bool:
    i, n = 0, len(compound)
    saw = False
    if i < n and (compound[i].isalpha() or compound[i] == "*"):
        j = i + 1
        while j < n and (compound[j].isalnum() or compound[j] in "-_"):
            j += 1
        if compound[i:j] != "*" and compound[i:j].lower() != el.tag:
            return False
        saw = True
        i = j
    while i < n:
        saw = True
        ch = compound[i]
        if ch == "#":
            j = i + 1
            while j < n and compound[j] not in "#.:[":
                j += 1
            if el.id != compound[i + 1 : j]:
                return False
            i = j
        elif ch == ".":
            return False  # the row under test has no classes
        elif ch == "[":
            j = compound.find("]", i)
            if j == -1 or not _match_attr(compound[i + 1 : j], el):
                return False
            i = j + 1
        elif compound.startswith(":not(", i):
            start = i + 5
            depth = 1
            j = start
            while j < n and depth:
                if compound[j] == "(":
                    depth += 1
                elif compound[j] == ")":
                    depth -= 1
                j += 1
            inner = compound[start : j - 1]
            if any(_matches(part, el) for part in _split_selectors(inner)):
                return False
            i = j
        else:
            return False  # :hover and other state, or an unknown selector, does not apply
    return saw


def _skip_parens(selector: str, i: int) -> int:
    """Index after the matching ')' for a '(' at i, or the end of the string."""
    depth, quote = 0, ""
    n = len(selector)
    while i < n:
        if quote:
            quote = "" if selector[i] == quote else quote
        elif selector[i] in "\"'":
            quote = selector[i]
        elif selector[i] == "(":
            depth += 1
        elif selector[i] == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def _specificity(selector: str) -> tuple[int, int, int]:
    """CSS Selectors 4: :is(), :not() and :has() count as their most specific argument, :where() as nothing."""
    ids = classes = types = 0
    i, n = 0, len(selector)

    def escape_end(j: int) -> int:
        # CSS Syntax 3: `\` + 1-6 hex digits (+ optional single whitespace), or `\` + any single character.
        j += 1
        if j >= n:
            return j
        if selector[j] in "0123456789abcdefABCDEF":
            end = min(j + 6, n)
            while j < end and selector[j] in "0123456789abcdefABCDEF":
                j += 1
            if j < n and selector[j] in " \t\n\r\f":
                j += 1
            return j
        return j + 1

    def name_end(j: int) -> int:
        while j < n:
            if selector[j] == "\\":
                j = escape_end(j)
            elif selector[j].isalnum() or selector[j] in "-_":
                j += 1
            else:
                break
        return j

    while i < n:
        ch = selector[i]
        if ch == "[":
            # The closing bracket is the next one outside quotes. Without one the rest is not counted.
            end, quote = None, ""
            j = i + 1
            while j < n:
                if quote:
                    if selector[j] == "\\" and j + 1 < n:
                        j += 2
                        continue
                    quote = "" if selector[j] == quote else quote
                elif selector[j] in "\"'":
                    quote = selector[j]
                elif selector[j] == "]":
                    end = j
                    break
                j += 1
            if end is None:
                break
            classes += 1
            i = end + 1
        elif ch == ":":
            element = selector.startswith("::", i)
            start = i + (2 if element else 1)
            i = name_end(start)
            name = selector[start:i].lower()
            args = ""
            if i < n and selector[i] == "(":
                end = _skip_parens(selector, i)
                args, i = selector[i + 1 : end - 1], end
            # CSS 2 pseudo-elements are still pseudo-elements when written with one colon.
            if element or name in ("before", "after", "first-line", "first-letter"):
                types += 1
            elif name in ("is", "not", "has"):
                a, b, c = max((_specificity(arg) for arg in _split_selectors(args)), default=(0, 0, 0))
                ids, classes, types = ids + a, classes + b, types + c
            elif name != "where":
                classes += 1
        elif ch in "#.":
            ids, classes = ids + (ch == "#"), classes + (ch == ".")
            i = name_end(i + 1)
        elif ch.isalpha() or ch == "\\":
            types += 1
            i = name_end(i)
        else:
            i += 1
    return (ids, classes, types)


def _display_decl(body: str) -> tuple[str, bool] | None:
    found = None
    for part in body.split(";"):
        part = part.strip()
        if not part or ":" not in part:
            continue
        prop, val = part.split(":", 1)
        if prop.strip().lower() != "display":
            continue
        important = bool(re.search(r"!important\s*$", val, re.I))
        val = re.sub(r"!important\s*$", "", val, flags=re.I).strip().lower()
        found = (val, important)
    return found


def display_of(css: str, el: El) -> str | None:
    """Winning display for el, against the classic UA `[hidden] { display: none }` rule.

    Author normal declarations beat user-agent normal ones; within an origin, specificity
    then source order. An author `display` that matches a hidden element therefore shows it
    unless the selector excludes `[hidden]` or an important rule hides it again.
    """
    candidates: list[tuple[int, tuple[int, int, int], int, str]] = []
    if "hidden" in el.attrs:
        candidates.append((0, (0, 1, 0), -1, "none"))  # user-agent, normal
    order = 0
    for selector_text, body in _style_rules(css):
        decl = _display_decl(body)
        if decl is None:
            continue
        value, important = decl
        for sel in _split_selectors(selector_text):
            if not _matches(sel, el):
                continue
            candidates.append((3 if important else 1, _specificity(sel), order, value))
            order += 1
    if not candidates:
        return None
    return max(candidates)[3]


def _served_style(tmp_path: Path) -> str:
    tiles = tmp_path / "tiles"
    tiles.mkdir()
    (tiles / "manifest.json").write_text("{}")
    client = TestClient(create_app(tiles))
    got = client.get("/style.css")
    assert got.status_code == 200
    return got.text


def test_a_pseudo_element_counts_as_a_type_selector() -> None:
    assert _specificity("div::before") == (0, 0, 2)
    assert _specificity("::after") == (0, 0, 1)
    assert _specificity("p:before") == (0, 0, 2)
    assert _specificity(":first-letter") == (0, 0, 1)


def test_a_functional_pseudo_class_argument_is_not_a_type_selector() -> None:
    assert _specificity(":nth-child(2n+1)") == (0, 1, 0)
    assert _specificity("div:nth-of-type(odd)") == (0, 1, 1)
    assert _specificity(":not(span)") == (0, 0, 1)


@pytest.mark.parametrize(
    ("selector", "want"),
    [
        (":is(#a, .b)", (1, 0, 0)),
        ("div:has(> span.x)", (0, 1, 2)),
        (":not(.a, #b)", (1, 0, 0)),
        (":where(#a, .b[x]) p", (0, 0, 1)),
        ('a[href$=".png"]', (0, 1, 1)),
        (':not([title=")"], #a)', (1, 0, 0)),
        ('p:is([data-x=")"]).b', (0, 2, 1)),
    ],
)
def test_specificity_of_functional_pseudo_classes_and_quoted_values(selector, want) -> None:
    assert _specificity(selector) == want


@pytest.mark.parametrize("value", ['"hello world"', '"a>b"', "'a+b ~ c'", '"x]y, z"'])
def test_a_quoted_attribute_value_is_not_split_at_combinators_or_commas(value) -> None:
    selector = f"#ctx [title={value}]"
    assert _split_selectors(selector) == [selector]
    assert _compounds(selector) == [("", "#ctx"), (" ", f"[title={value}]")]


@pytest.mark.parametrize("element", ["title", "sidebar", "bar"])
def test_a_hidden_panel_of_the_hud_stays_hidden(tmp_path: Path, element) -> None:
    css = _served_style(tmp_path)
    assert display_of(css, El("div", element, frozenset({"hidden"}), None)) == "none"
    assert display_of(css, El("div", element, frozenset(), None)) == "flex"


def test_a_hidden_fieldset_stays_hidden(tmp_path: Path) -> None:
    assert display_of(_served_style(tmp_path), El("fieldset", None, frozenset({"hidden"}), None)) == "none"


def test_hidden_child_of_ctx_stays_hidden(tmp_path: Path) -> None:
    css = _served_style(tmp_path)
    ctx = El("div", "ctx", frozenset(), None)
    hidden_row = El("div", None, frozenset({"hidden"}), ctx)
    shown_row = El("div", None, frozenset(), ctx)
    assert display_of(css, hidden_row) == "none"
    assert display_of(css, shown_row) == "flex"  # a visible row is still a flex row


def test_unclosed_attribute_selector_does_not_loop() -> None:
    """A matching :not() can hand _specificity a '[' with no ']'; that must finish."""

    def _alarm(*_args: object) -> None:
        raise AssertionError("malformed attribute selector did not terminate")

    previous = signal.signal(signal.SIGALRM, _alarm)
    signal.setitimer(signal.ITIMER_REAL, 1.0)
    try:
        # :not([unclosed) does not exclude the div, so display_of still scores the rule.
        el = El("div", None, frozenset(), None)
        assert display_of("div:not([unclosed) { display: block }", el) == "block"
        # missing ']' is end-of-string: the type still counts, the open attr does not
        assert _specificity("div[hidden") == (0, 0, 1)
        assert _specificity("[hidden]") == (0, 1, 0)
        assert _specificity("span[hidden]div[open") == (0, 1, 2)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)
        signal.signal(signal.SIGALRM, previous)


def test_specificity_handles_css_escapes() -> None:
    assert _specificity(r".md\:flex") == (0, 1, 0)
    assert _specificity(r".w-1\.5") == (0, 1, 0)
    assert _specificity(r"#a\:b") == (1, 0, 0)
    assert _specificity(r"\31 a.md\:flex") == (0, 1, 1)
    assert _specificity(r"div.md\:flex:hover") == (0, 2, 1)
