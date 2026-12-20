"""openHire in web/app.js and arena/src/app.js, run in Node against a stub DOM: what each button orders."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from .test_site_app import function_source

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")

HARNESS = """
const el = () => ({
  kids: {}, value: "", querySelector(s) { return (this.kids[s] ||= el()); }, replaceChildren(...k) { this.children = k; },
  showModal() {}, close() {},
});
const nodes = {};
const $ = (id) => (nodes[id] ||= el());
const document = { createElement: el };
const Option = function (text, value) { this.value = value; };
const SERVICE = { merc: { name: "Mercenary" }, guard: { name: "Guard" } };
const duration = String, nemesisName = String, minutesOf = () => 1320;
const you = () => ({ treasury: 100, nemesis: null });
const orders = {};
let clicked;
const order = (name, payload) => { orders[clicked] = payload; };
const lastState = {
  you: 1, tick: 5, price_factor: 1, players: [{ id: 1, name: "Me" }, { id: 2, name: "Bot" }, { id: 3, name: "Foe" }],
  contracts: HUNTED ? [{ bot: 2, status: "active", kind: "merc", target: 1, hirer: 3, price: 20 }] : [],
  bots_for_hire: { 2: { free_in: 0, quotes: { merc: 20, guard: 30 } } },
};
OPEN_HIRE
openHire(2);
$("hire-when").value = "at";
for (const [i, kind] of ["merc", "guard"].entries()) {
  clicked = kind;
  $("hire-options").children[i].querySelector("button").onclick();
}
console.log(JSON.stringify(orders));
"""


def orders(page: str, hunted: bool) -> dict:
    source = function_source((ROOT / page).read_text(), "function openHire(bot)")
    script = HARNESS.replace("HUNTED", json.dumps(hunted)).replace("OPEN_HIRE", source)
    r = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.skipif(NODE is None, reason="needs node")
@pytest.mark.parametrize("page", ["web/app.js", "arena/src/app.js"])
def test_a_buy_off_starts_now_whatever_the_start_field_says(page: str) -> None:
    sent = orders(page, hunted=True)
    assert sent["merc"]["offer"] == 40
    assert "start" not in sent["merc"]  # a dated hire queues and leaves the hunt running, at double the price
    assert sent["guard"]["start"] == 1320


@pytest.mark.skipif(NODE is None, reason="needs node")
@pytest.mark.parametrize("page", ["web/app.js", "arena/src/app.js"])
def test_an_ordinary_mercenary_still_takes_a_start(page: str) -> None:
    assert orders(page, hunted=False)["merc"]["start"] == 1320
