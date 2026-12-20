"""site/app.js: the Atlas page's area switching, run in Node against stubs (the page itself needs a browser)."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent / "site" / "app.js"
NODE = shutil.which("node")


def function_source(src: str, header: str) -> str:
    """The text of the function that starts with `header`, up to its matching closing brace."""
    start = src.index(header)
    depth = 0
    for i in range(src.index("{", start), len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[start : i + 1]
    raise ValueError(f"unbalanced {header!r}")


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
const choose = (name) => { chosen = name; layers = ["paint-b"]; };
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
  process.stdout.write(JSON.stringify({ area: area.id, layers, styles: $("styles").children.length, log }));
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
    assert result["layers"] == ["paint-b"]  # B's painted layer is not removed
    assert result["styles"] == 1  # nor its style buttons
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
