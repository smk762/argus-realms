"""web/app.js and arena/src/app.js, run in Node: a state that names a hex the page has no geometry for, or lacks one
it has, must not stop the map from being drawn."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from .test_site_app import function_source

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")

HARNESS = """
const hexes = new Map([["a", { properties: { h3: "a", lng: 1, lat: 2 } }],
                       ["b", { properties: { h3: "b", lng: 3, lat: 4 } }]]);
const sources = {};
const map = { getSource: (name) => ({ setData: (data) => { sources[name] = data.features; } }) };
const colorOf = () => "#fff", unitId = () => "icon", faceOf = () => "s", health = () => ({ pct: 100, colour: "#fff" });
const meta = { shield_looks: { plain: "" } }, look = {};
FUNCTIONS
const unit = (id, hex, path) => ({ id, user_id: id, hex, path, on_map: true, class: "tank", kills: 0 });
const state = {
  you: 1, players: [{ id: 1, name: "Me" }, { id: 2, name: "Bot" }], cities: [],
  hexes: [{ h3: "a", playable: true, owner: null }], // nothing about "b"
  units: [unit(1, "a", ["gone", "b"]), unit(2, "gone", [])],
};
const lastState = state;
const myUnit = () => state.units[0];
draw(state);
console.log(JSON.stringify({
  hexes: sources.hexes.length, units: sources.units.length + sources.you.length,
  route: sources.route[0].geometry.coordinates, menu: hexMenu("b", { x: 0, y: 0 }, true),
}));
"""


@pytest.mark.skipif(NODE is None, reason="needs node")
@pytest.mark.parametrize("page", ["web/app.js", "arena/src/app.js"])
def test_a_hex_missing_on_either_side_is_skipped(page: str) -> None:
    src = (ROOT / page).read_text()
    headers = ("function centreOf(h3)", "function draw(st)", "function hexMenu(h3, point, force)")
    script = HARNESS.replace("FUNCTIONS", "\n".join(function_source(src, h) for h in headers))
    r = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"hexes": 1, "units": 1, "route": [[1, 2], [3, 4]], "menu": None}
