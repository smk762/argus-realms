"""web/app.js: a startup failure forgets the saved game only when the session is gone."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_a_startup_error_keeps_the_saved_game_unless_the_session_is_gone() -> None:
    src = (ROOT / "web" / "app.js").read_text()
    assert 'catch { store.del("solo"); }' not in src
    script = r"""
const fs = require("node:fs");
const assert = require("node:assert/strict");
const src = fs.readFileSync("web/app.js", "utf8");
const m = src.match(/function forgetSavedGame\(err\) \{[\s\S]*?\n\}/);
assert.ok(m, "forgetSavedGame");
const forget = new Function(`${m[0]}\nreturn forgetSavedGame;`)();
assert.equal(forget(new Error("404 no such session")), true);
assert.equal(forget(new Error("500 unavailable")), false);
assert.equal(forget(new Error("Failed to fetch")), false);
assert.match(src, /if \(!forgetSavedGame\(e\)\) throw e;/);
"""
    subprocess.run(["node", "-e", script], cwd=ROOT, check=True)
