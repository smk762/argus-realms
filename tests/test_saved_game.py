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

// Extract the start-form onsubmit handler by balancing braces (handling strings, templates, and comments)
// rather than stopping at the first `\n  };` indentation sequence.
function extractBalancedBlock(source, startMarker) {
  const start = source.indexOf(startMarker);
  assert.ok(start >= 0, `missing ${startMarker}`);
  const openBrace = source.indexOf("{", start + startMarker.length);
  assert.ok(openBrace >= 0, `missing opening brace for ${startMarker}`);
  let depth = 0;
  let i = openBrace;
  while (i < source.length) {
    const ch = source[i];
    const next = source[i + 1];
    if (ch === "/" && next === "/") {
      const nl = source.indexOf("\n", i + 2);
      i = nl === -1 ? source.length : nl + 1;
      continue;
    }
    if (ch === "/" && next === "*") {
      const end = source.indexOf("*/", i + 2);
      assert.ok(end >= 0, "unterminated block comment");
      i = end + 2;
      continue;
    }
    if (ch === "'" || ch === '"' || ch === "`") {
      i += 1;
      while (i < source.length && source[i] !== ch) {
        if (source[i] === "\\") i += 2;
        else i += 1;
      }
      assert.ok(i < source.length, "unterminated string literal");
      i += 1;
      continue;
    }
    if (ch === "{") depth += 1;
    else if (ch === "}") {
      depth -= 1;
      if (depth === 0) return source.slice(start, i + 1);
    }
    i += 1;
  }
  assert.fail(`unbalanced braces for ${startMarker}`);
}

// Verify brace-balanced extraction is not truncated by a nested `\n  };` inside the handler.
const synthetic = '$("start-form").onsubmit = async (e) => {\n  const inner = () => {\n    return 1;\n  };\n  store.del(SAVE_KEY);\n};';
assert.ok(extractBalancedBlock(synthetic, '$("start-form").onsubmit = async').includes("store.del(SAVE_KEY)"));

const submitHandlerSrc = extractBalancedBlock(src, '$("start-form").onsubmit = async');
const arrowExpr = submitHandlerSrc.slice(submitHandlerSrc.indexOf("async"));

async function runSubmit(apiImpl) {
  const saved = new Map([["arena-save", "v3-payload-blob"], ["solo", "local"]]);
  const delLog = [];
  const toasts = [];
  let closed = false;
  let began = null;
  const mockStore = {
    get: (k) => (saved.has(k) ? saved.get(k) : null),
    set: (k, v) => { saved.set(k, v); return true; },
    del: (k) => { delLog.push(k); saved.delete(k); },
  };
  const mockDollar = (id) => ({ close: () => { if (id === "start") closed = true; } });
  class MockFormData {
    get(k) { return { name: "Hero", unit_class: "barbarian", subscriber: null, region: "cook-strait" }[k] ?? null; }
    getAll(k) { return k === "bots" ? ["jackal"] : []; }
  }
  const handler = new Function(
    "SAVE_KEY", "store", "api", "toast", "$", "begin", "FormData", "location",
    `return (${arrowExpr});`,
  )(
    "arena-save",
    mockStore,
    apiImpl,
    (msg) => { toasts.push(msg); },
    mockDollar,
    async (id) => { began = id; },
    MockFormData,
    { search: "" },
  );
  await handler({ preventDefault: () => {}, target: {} });
  return { saved, delLog, toasts, closed, began };
}

(async () => {
  // Failed /api/solo (409 or 422) must leave arena-save intact.
  for (const status of ["409 conflict", "422 unprocessable"]) {
    const res = await runSubmit(async () => { throw new Error(status); });
    assert.equal(res.saved.get("arena-save"), "v3-payload-blob", `arena-save must stay intact on ${status}`);
    assert.equal(res.delLog.includes("arena-save"), false);
    assert.equal(res.toasts[0], status);
    assert.equal(res.began, null);
    assert.equal(res.closed, false);
  }

  // Successful /api/solo clears arena-save and begins the new game.
  const ok = await runSubmit(async () => ({ id: "local", seed: "0".repeat(64), region: "cook-strait" }));
  assert.equal(ok.saved.has("arena-save"), false, "arena-save must be cleared once /api/solo succeeds");
  assert.equal(ok.delLog[0], "arena-save");
  assert.equal(ok.closed, true);
  assert.equal(ok.began, "local");
})().catch((err) => { console.error(err); process.exit(1); });
"""
    subprocess.run(["node", "-e", script], cwd=ROOT, check=True)


def test_arena_refused_save_backups_are_pruned_and_evicted_on_quota_pressure() -> None:
    """Refused-save backups are bounded so repeated refusals cannot exhaust localStorage quota."""
    script = r"""
const fs = require("node:fs");
const assert = require("node:assert/strict");
const src = fs.readFileSync("arena/src/app.js", "utf8");

const prefixMatch = src.match(/const REFUSED_SAVE_PREFIX = [^;]+;/);
assert.ok(prefixMatch, "REFUSED_SAVE_PREFIX constant");
const fnMatch = src.match(/function backupRefusedSave\([\s\S]*?\n\}/);
assert.ok(fnMatch, "backupRefusedSave helper");

const backupRefusedSave = new Function(`${prefixMatch[0]}\n${fnMatch[0]}\nreturn backupRefusedSave;`)();

const data = new Map([["arena-save", "active-blob"]]);
const storage = {
  get: (k) => (data.has(k) ? data.get(k) : null),
  set: (k, v) => { data.set(k, v); return true; },
  del: (k) => { data.delete(k); },
  keys: () => [...data.keys()],
};

backupRefusedSave("blob-1", storage, 1700000001000);
backupRefusedSave("blob-2", storage, 1700000002000);
backupRefusedSave("blob-3", storage, 1700000003000);
backupRefusedSave("blob-4", storage, 1700000004000);

const backupKeys = [...data.keys()]
  .filter((k) => k.startsWith("arena-save-refused-") && k !== "arena-save-refused-last")
  .sort();
assert.deepEqual(backupKeys, ["arena-save-refused-1700000003000", "arena-save-refused-1700000004000"]);
assert.equal(data.get("arena-save"), "active-blob");

// Under quota pressure, older refused backups are evicted before giving up.
const tight = new Map([["arena-save", "active-blob"]]);
const MAX_BYTES = 30;
const used = () => [...tight.values()].reduce((acc, v) => acc + v.length, 0);
const tightStore = {
  get: (k) => (tight.has(k) ? tight.get(k) : null),
  set: (k, v) => {
    const prev = tight.has(k) ? tight.get(k).length : 0;
    if (used() - prev + v.length > MAX_BYTES) return false;
    tight.set(k, v);
    return true;
  },
  del: (k) => { tight.delete(k); },
  keys: () => [...tight.keys()],
};
const k1 = backupRefusedSave("1234567890", tightStore, 1700000010000);
assert.equal(k1, "arena-save-refused-1700000010000");
const k2 = backupRefusedSave("abcdefghij12345", tightStore, 1700000020000);
assert.equal(k2, "arena-save-refused-1700000020000");
assert.equal(tight.has(k1), false, "older backup must be evicted when quota is tight");
assert.equal(tight.get("arena-save"), "active-blob", "active save must remain untouched");
"""
    subprocess.run(["node", "-e", script], cwd=ROOT, check=True)
