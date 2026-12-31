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


def test_arena_refused_save_is_backed_up_and_kept_until_new_game_confirmed() -> None:
    """Refused arena saves (409/422) must be backed up and kept until the player confirms a new game."""
    src = (ROOT / "arena" / "src" / "app.js").read_text()
    design = (ROOT / "arena" / "DESIGN.md").read_text()

    # The restore() catch block must not immediately delete the active save on 409/422.
    assert "if (refused) { store.del(SAVE_KEY);" not in src
    assert "arena-save-refused-" in design

    script = r"""
const fs = require("node:fs");
const assert = require("node:assert/strict");
const src = fs.readFileSync("arena/src/app.js", "utf8");

const prefixMatch = src.match(/const REFUSED_SAVE_PREFIX = [^;]+;/);
assert.ok(prefixMatch, "REFUSED_SAVE_PREFIX constant");
const fnMatch = src.match(/function backupRefusedSave\([\s\S]*?\n\}/);
assert.ok(fnMatch, "backupRefusedSave helper");

const backupRefusedSave = new Function(`${prefixMatch[0]}\n${fnMatch[0]}\nreturn backupRefusedSave;`)();

const data = new Map([["arena-save", "v3-payload-blob"], ["solo", "local"]]);
const storage = {
  get: (k) => (data.has(k) ? data.get(k) : null),
  set: (k, v) => { data.set(k, v); return true; },
  del: (k) => { data.delete(k); },
};

// First refusal backs up the blob under arena-save-refused-<timestamp> without clearing arena-save.
const key1 = backupRefusedSave("v3-payload-blob", storage, 1700000000000);
assert.equal(key1, "arena-save-refused-1700000000000");
assert.equal(data.get(key1), "v3-payload-blob");
assert.equal(data.get("arena-save"), "v3-payload-blob");
assert.equal(data.get("solo"), "local");

// Reloading before starting a new game reuses the existing backup instead of duplicating blobs.
const key2 = backupRefusedSave("v3-payload-blob", storage, 1700000005000);
assert.equal(key2, key1);
assert.equal([...data.keys()].filter((k) => k.startsWith("arena-save-refused-17")).length, 1);

// A different refused blob gets its own timestamped backup.
const key3 = backupRefusedSave("different-blob", storage, 1700000010000);
assert.equal(key3, "arena-save-refused-1700000010000");
assert.equal(data.get(key3), "different-blob");

// Storage quota failure returns null and never throws.
const full = { get: () => null, set: () => false, del: () => {} };
assert.equal(backupRefusedSave("v3-payload-blob", full, 1700000020000), null);

// Active save is cleared only inside start-form onsubmit after /api/solo succeeds.
const submitBlock = src.match(/\$\("start-form"\)\.onsubmit = async[\s\S]*?\n  \};/);
assert.ok(submitBlock, "start-form onsubmit handler");
const apiIdx = submitBlock[0].indexOf('api("/api/solo"');
const delIdx = submitBlock[0].indexOf("store.del(SAVE_KEY)");
assert.ok(apiIdx >= 0 && delIdx > apiIdx, "store.del(SAVE_KEY) must run after /api/solo succeeds");
"""
    subprocess.run(["node", "-e", script], cwd=ROOT, check=True)
