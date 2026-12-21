"""A hidden row inside #ctx must stay hidden.

`#ctx div { display: flex }` is an author rule of specificity (1, 0, 1). That beats
the user-agent `[hidden] { display: none }` rule, so a context-menu row marked
hidden still renders. The stylesheet is the one the arena serves at /style.css.
"""

import re
import signal
from pathlib import Path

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


def _split_selectors(selector: str) -> list[str]:
    parts, buf, depth = [], [], 0
    for ch in selector:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf).strip())
    return [p for p in parts if p]


def _compounds(selector: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    buf: list[str] = []
    depth = 0
    combinator = ""
    i, n = 0, len(selector)
    while i < n:
        ch = selector[i]
        if ch == "(":
            depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch == ")":
            depth -= 1
            buf.append(ch)
            i += 1
            continue
        if depth == 0 and ch in ">+~":
            compound = "".join(buf).strip()
            if compound:
                tokens.append((combinator, compound))
                buf = []
            combinator = ch
            i += 1
            continue
        if depth == 0 and ch.isspace():
            compound = "".join(buf).strip()
            if compound:
                tokens.append((combinator, compound))
                buf = []
                combinator = " "
            i += 1
            while i < n and selector[i].isspace():
                i += 1
            if i < n and selector[i] in ">+~":
                combinator = selector[i]
                i += 1
            continue
        buf.append(ch)
        i += 1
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
    depth = 0
    n = len(selector)
    while i < n:
        if selector[i] == "(":
            depth += 1
        elif selector[i] == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def _specificity(selector: str) -> tuple[int, int, int]:
    ids = len(re.findall(r"#[A-Za-z0-9_-]+", selector))
    classes = len(re.findall(r"\.[A-Za-z0-9_-]+", selector))
    attrs = len(re.findall(r"\[[^\]]+\]", selector))
    pseudos = [p for p in re.findall(r"(?<!:):(?!:)([A-Za-z_-]+)", selector) if p != "not"]
    types = 0
    i, n = 0, len(selector)
    while i < n:
        if selector[i] in " \t\n>+~,":
            i += 1
            continue
        if selector[i] in "#.:[":
            if selector[i] == "[":
                end = selector.find("]", i)
                # find returns -1 when ']' is missing; +1 would restart the scan at 0.
                i = n if end == -1 else end + 1
            elif selector[i] == ":":
                if selector.startswith("::", i):
                    i += 2
                    types += 1
                    while i < n and (selector[i].isalnum() or selector[i] in "-_"):
                        i += 1
                    if i < n and selector[i] == "(":
                        i = _skip_parens(selector, i)
                elif selector.startswith((":not(", ":is(", ":has("), i):
                    i = selector.find("(", i) + 1
                else:
                    i += 1
                    while i < n and (selector[i].isalnum() or selector[i] in "-_"):
                        i += 1
                    if i < n and selector[i] == "(":
                        i = _skip_parens(selector, i)
            else:
                i += 1
                while i < n and (selector[i].isalnum() or selector[i] in "-_"):
                    i += 1
            continue
        if selector[i] == "*":
            i += 1
            continue
        if selector[i].isalpha():
            types += 1
            while i < n and (selector[i].isalnum() or selector[i] in "-_"):
                i += 1
            continue
        i += 1
    return (ids, classes + attrs + len(pseudos), types)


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


def test_a_functional_pseudo_class_argument_is_not_a_type_selector() -> None:
    assert _specificity(":nth-child(2n+1)") == (0, 1, 0)
    assert _specificity("div:nth-of-type(odd)") == (0, 1, 1)
    assert _specificity(":not(span)") == (0, 0, 1)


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
