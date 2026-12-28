"""site/app.js: the Atlas page's area switching, run in Node against stubs (the page itself needs a browser)."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent / "site" / "app.js"
NODE = shutil.which("node")


# A `/` after one of these is a regex literal, not division (so a `}` inside it is not structural).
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
    """The text of the function that starts with `header`, up to its matching closing brace.

    Braces inside strings, template literals, regex literals and comments are not structural,
    and a `{` in the signature (a default value, or a block in a default) is not the body.
    """
    start = src.index(header)
    try:
        open_at = _function_body_open(src, start)
        close_at = _matching_brace(src, open_at)
    except ValueError:
        raise ValueError(f"unbalanced {header!r}") from None
    return src[start : close_at + 1]


def _function_body_open(src: str, start: int) -> int:
    """Index of the body's `{`, after the parameter list — not a brace in a default value."""
    paren = 0
    for _i, ch in _js_atoms(src, start):
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren -= 1
        elif ch == "{" and paren == 0:
            return _i
    raise ValueError("no function body")


def _matching_brace(src: str, open_at: int) -> int:
    depth = 0
    for i, ch in _js_atoms(src, open_at):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
    raise ValueError("unbalanced brace")


def _js_atoms(src: str, i: int):
    """Yield (index, char) for code-level `(){}`.

    Skips strings, comments, regex literals, and the literal parts of templates. The `{` `}`
    of a `${...}` interpolation are template syntax and are not yielded; braces inside that
    expression are. A `}` that only closes the interpolation does not change brace depth.
    """
    n = len(src)
    modes = ["code"]  # code | line | block | str | tmpl | expr | re | reclass
    quotes = []
    expr_rel = []  # brace depth inside each `${` expression; 0 means the next `}` closes it
    last = "op"  # "value" => a following `/` is division; otherwise it may start a regex

    while i < n:
        mode = modes[-1]
        c = src[i]
        if mode in ("re", "reclass") and c == "\n":
            while modes and modes[-1] in ("re", "reclass"):
                modes.pop()
            i += 1
            continue
        if mode == "line":
            if c == "\n":
                modes.pop()
            i += 1
            continue
        if mode == "block":
            if c == "*" and i + 1 < n and src[i + 1] == "/":
                modes.pop()
                i += 2
                continue
            i += 1
            continue
        if mode == "str":
            if c == "\\" and i + 1 < n:
                i += 2
                continue
            if c == quotes[-1]:
                modes.pop()
                quotes.pop()
                last = "value"
            i += 1
            continue
        if mode == "tmpl":
            if c == "\\" and i + 1 < n:
                i += 2
                continue
            if c == "`":
                modes.pop()
                last = "value"
                i += 1
                continue
            if c == "$" and i + 1 < n and src[i + 1] == "{":
                modes.append("expr")
                expr_rel.append(0)
                last = "op"
                i += 2
                continue
            i += 1
            continue
        if mode == "reclass":
            if c == "\\" and i + 1 < n:
                i += 2
                continue
            if c == "]":
                modes.pop()
            i += 1
            continue
        if mode == "re":
            if c == "\\" and i + 1 < n:
                i += 2
                continue
            if c == "[":
                modes.append("reclass")
                i += 1
                continue
            if c == "/":
                modes.pop()
                i += 1
                while i < n and (src[i].isalnum() or src[i] in "_$"):
                    i += 1
                last = "value"
                continue
            i += 1
            continue
        if c in " \t\r\n\f\v":
            i += 1
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            modes.append("line")
            i += 2
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            modes.append("block")
            i += 2
            continue
        if c == "/" and last != "value":
            modes.append("re")
            i += 1
            continue
        if c == "/":
            last = "op"
            i += 1
            continue
        if c in "'\"":
            modes.append("str")
            quotes.append(c)
            i += 1
            continue
        if c == "`":
            modes.append("tmpl")
            i += 1
            continue
        if c == "{":
            if mode == "expr":
                expr_rel[-1] += 1
            last = "op"
            yield i, c
            i += 1
            continue
        if c == "}":
            if mode == "expr" and expr_rel[-1] == 0:
                modes.pop()
                expr_rel.pop()
                i += 1
                continue
            if mode == "expr":
                expr_rel[-1] -= 1
            # After `}`, `/` is a regex under ASI more often than division.
            last = "op"
            yield i, c
            i += 1
            continue
        if c in "()":
            last = "op" if c == "(" else "value"
            yield i, c
            i += 1
            continue
        if c == "[":
            last = "op"
            i += 1
            continue
        if c == "]":
            last = "value"
            i += 1
            continue
        if c.isalpha() or c in "_$":
            j = i + 1
            while j < n and (src[j].isalnum() or src[j] in "_$"):
                j += 1
            last = "op" if src[i:j] in _REGEX_AFTER else "value"
            i = j
            continue
        if c.isdigit() or (c == "." and i + 1 < n and src[i + 1].isdigit()):
            i += 1
            while i < n and (src[i].isalnum() or src[i] in "._"):
                i += 1
            last = "value"
            continue
        last = "op"
        i += 1


# Area A's manifest is slow and then fails; B, chosen while A loads, loads and is shown. A's failure must leave B be.
HARNESS = """
const log = [];
const node = () => ({ children: [], replaceChildren(...k) { this.children = k; }, textContent: "" });
const nodes = {};
const $ = (id) => (nodes[id] ||= node());
const store = { set() {} };
const history = { replaceState() {} };
const map = {
  removeLayer: (id) => log.push(["removeLayer", id]), removeSource: (id) => log.push(["removeSource", id]),
  fitBounds: (frame) => log.push(["fitBounds", frame]),
  getSource: () => undefined, getLayer: () => undefined, setLayoutProperty: () => {},
};
let nameLayers = [];
const BASEMAP_PLACES = [];
const padding = () => 0;
let failA;
const byId = {
  a: { id: "a", frame: "A", styles: ["x"] },
  b: { id: "b", frame: "B", styles: ["y"] },
};
const ready = (a) => a.id === "a" ? new Promise((_, rej) => { failA = rej; }) : Promise.resolve();
let layers = [];
let area;
let chosen;
const showArea = (a) => log.push(["showArea", a.id]);
const styleTip = () => "";
const choose = (name) => {
  chosen = name;
  layers = ["paint-" + area.id + "-" + name];
  log.push(["choose", area.id, name]);
};
const applyOpacity = () => {};
const document = { createElement: () => ({ dataset: {} }) };
console.warn = () => {};
__CLEAR__
__CHOOSE__
(async () => {
  const pickA = chooseArea("a");
  await chooseArea("b");
  failA(new Error("A's manifest is unreachable"));
  await pickA;
  process.stdout.write(JSON.stringify({ area: area.id, chosen, layers, styles: $("styles").children.length, log }));
})();
"""


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_stale_areas_failure_leaves_the_area_chosen_since():
    choose_area = function_source(APP.read_text(), "async function chooseArea(id) {")
    clear_names = function_source(APP.read_text(), "function clearNames() {")
    assert re.search(r"area\s*=\s*byId\[id\]", choose_area)
    out = subprocess.run(
        [NODE, "-e", HARNESS.replace("__CLEAR__", clear_names).replace("__CHOOSE__", choose_area)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    result = json.loads(out)
    assert result["area"] == "b"
    assert result["chosen"] == "y"
    assert result["layers"] == ["paint-b-y"]  # B's painted layer is not overwritten or removed
    assert result["styles"] == 1  # nor its style buttons
    assert ["choose", "b", "y"] in result["log"] and not any(e[0] == "choose" and e[1] == "a" for e in result["log"])
    assert ["fitBounds", "B"] not in result["log"] and not any(e[0] == "removeLayer" for e in result["log"])


# Area B is shown with its place names; then a switch to A fails. A's failure must take B's names off the map and
# give the basemap's own place labels back, so no label of B's sits over A's frame.
NAMES_HARNESS = """
const log = [];
const node = () => ({ children: [], replaceChildren(...k) { this.children = k; }, textContent: "" });
const nodes = {};
const $ = (id) => (nodes[id] ||= node());
const store = { set() {} };
const history = { replaceState() {} };
let nameLayers = ["names-0", "names-1"];
const BASEMAP_PLACES = ["label_city"];
const map = {
  removeLayer: (id) => log.push(["removeLayer", id]), removeSource: (id) => log.push(["removeSource", id]),
  getSource: (id) => (id === "names" ? {} : undefined),
  getLayer: (id) => (BASEMAP_PLACES.includes(id) ? {} : undefined),
  setLayoutProperty: (id, p, val) => log.push(["setLayoutProperty", id, p, val]),
  setMaxBounds() {}, setMinZoom() {}, setMaxZoom() {},
  fitBounds: (frame) => log.push(["fitBounds", frame]),
};
const padding = () => 0;
const byId = {
  a: { id: "a", frame: "A", styles: ["x"] },
  b: { id: "b", frame: "B", styles: ["y"], labels: "b.geojson" },
};
const ready = () => Promise.reject(new Error("A's tiles are unreachable"));
let layers = ["paint-b"];
let area = byId.b;
let chosen;
const styleTip = () => "";
const choose = () => {};
const applyOpacity = () => {};
const document = { createElement: () => ({ dataset: {} }) };
console.warn = () => {};
__CLEAR__
__CHOOSE__
(async () => {
  await chooseArea("a");
  process.stdout.write(JSON.stringify({ nameLayers, layers, log }));
})();
"""


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_failed_area_takes_the_previous_areas_place_names_off_the_map():
    src = APP.read_text()
    out = subprocess.run(
        [
            NODE,
            "-e",
            NAMES_HARNESS.replace("__CLEAR__", function_source(src, "function clearNames() {")).replace(
                "__CHOOSE__", function_source(src, "async function chooseArea(id) {")
            ),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    result = json.loads(out)
    log = result["log"]
    assert result["nameLayers"] == []
    assert ["removeLayer", "names-0"] in log and ["removeLayer", "names-1"] in log
    assert ["removeSource", "names"] in log
    assert ["setLayoutProperty", "label_city", "visibility", "visible"] in log


# B is shown, with its camera limits; then a switch to A fails. The camera still has to reach A's frame.
LIMITS_HARNESS = """
const limits = { MaxBounds: "B", MinZoom: 5, MaxZoom: 9 };
const fitted = [];
const node = () => ({ children: [], replaceChildren() {}, textContent: "" });
const $ = node;
const store = { set() {} };
const history = { replaceState() {} };
const map = new Proxy({}, { get: (_, name) => (value) => {
  if (name === "fitBounds") fitted.push({ frame: value, limits: { ...limits } });
  else if (name.startsWith("set") && name.slice(3) in limits) limits[name.slice(3)] = value;
} });
const padding = () => 0;
const byId = { a: { id: "a", frame: "A", styles: ["x"] }, b: { id: "b", frame: "B", styles: ["y"] } };
const ready = () => Promise.reject(new Error("A's tiles are unreachable"));
let layers = [], area = byId.b, chosen, nameLayers = [];
const clearNames = () => {};
console.warn = () => {};
__CHOOSE__
chooseArea("a").then(() => process.stdout.write(JSON.stringify(fitted)));
"""


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_failed_area_is_framed_without_the_previous_areas_camera_limits():
    choose_area = function_source(APP.read_text(), "async function chooseArea(id) {")
    script = LIMITS_HARNESS.replace("__CHOOSE__", choose_area)
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, check=True, timeout=60).stdout
    assert json.loads(out) == [{"frame": "A", "limits": {"MaxBounds": None, "MinZoom": None, "MaxZoom": None}}]


# Braces in strings, templates, regex and comments are not the function's braces, and neither is a `{` in the
# signature. The old counter cut the slice at the first of those, or ran it into the next function.
_BRACE_SAMPLE = r"""
function cut(x = { a: "}" }, y = () => { return "}"; }) {
  const s = "}";
  const q = '}';
  // }
  /* } { */
  const t = `}${x}`;
  const u = `${"}"}`;
  const re = /}/g;
  const cls = /[}]/;
  const realms = /^([^/}]+)$/;
  const commented = `${ /* } */ 1}`;
  const div = width / height;
  return s;
}
function overrun() {
  // {
  const s = "{";
  return s;
}
function neighbour() { return 1; }
"""


def _slice_between(src: str, start_at: str, end_at: str) -> str:
    start = src.index(start_at)
    end = src.index(end_at, start)
    return src[start:end]


def _assert_parses(js: str) -> None:
    """The extracted text is a complete function, not a slice that happens to contain the looked-for line."""
    if NODE is None:
        pytest.skip("needs node")
    trimmed = js.strip()
    assert trimmed.startswith(("function ", "async function ")), js[:80]
    # Compile as a statement (rejects unbalanced parens like `function a(){}) + (function b(){}`) and evaluate as
    # one parenthesised expression whose Function.prototype.toString equals the whole slice (rejects two functions
    # joined by an operator such as `,`, `+`, or `||`).
    check = (
        "const vm = require('node:vm');"
        f"const src = {json.dumps(trimmed)};"
        "new vm.Script(src);"
        "const fn = new vm.Script('(' + src + '\\n)').runInNewContext(Object.create(null), { timeout: 100 });"
        "if (typeof fn !== 'function' || fn.toString() !== src) process.exit(1);"
    )
    parsed = subprocess.run([NODE, "-e", check], capture_output=True, text=True)
    assert parsed.returncode == 0, parsed.stderr or f"not a single function: {js[:80]}"


def test_function_source_skips_braces_in_strings_comments_templates_regex_and_signatures():
    cut = _slice_between(_BRACE_SAMPLE, "function cut", "\nfunction overrun")
    overrun = _slice_between(_BRACE_SAMPLE, "function overrun", "\nfunction neighbour")
    # Header is only the name: a `{` in the default must not be taken as the body.
    assert function_source(_BRACE_SAMPLE, "function cut") == cut
    # Header itself contains the signature braces, including a `}` inside a string and an arrow body.
    assert function_source(_BRACE_SAMPLE, cut.split("\n", 1)[0]) == cut
    # A `{` inside a comment or string must not run the slice into the next function.
    assert function_source(_BRACE_SAMPLE, "function overrun() {") == overrun
    assert cut.rstrip().endswith("}") and overrun.rstrip().endswith("}")
    assert "return s;" in cut and "function neighbour" not in overrun

    # The functions these tests execute are taken from site/app.js; the slice must end on their real close
    # (templates like `/{z}/{x}/{y}`, nested `${...}`, and regexes must not move it) and parse.
    src = APP.read_text()
    slices = [cut, overrun]
    for header, nxt in (
        ("function clearNames() {", "function showNames"),
        ("function externalize(root) {", "externalize(document)"),
        ("function addStyle(a, name) {", "async function chooseArea"),
        ("async function chooseArea(id) {", "for (const a of areas)"),
        ("function styleTip(a, name) {", "function step"),
        ("function explain(a, name) {", "function choose(name)"),
    ):
        got = function_source(src, header)
        assert got.rstrip().endswith("}"), header
        rest = src[src.index(got) + len(got) :].lstrip()
        assert rest.startswith(nxt), (header, rest[:80])
        slices.append(got)
    # Last, so a machine without node still runs every assertion above before the test reports a skip.
    for js in slices:
        _assert_parses(js)


@pytest.mark.parametrize(
    "js",
    [
        "x = 1;",
        "a(); b();",
        "function a() {}\nfunction b() {}",
        "function a(){}) + (function b(){}",
        "function a(){}, function b(){}",
        "function a(){} + function b(){}",
        "function a(){} || function b(){}",
    ],
)
def test_the_parse_check_rejects_what_is_not_one_function(js):
    if NODE is None:
        pytest.skip("needs node")
    with pytest.raises(AssertionError):
        _assert_parses(js)
