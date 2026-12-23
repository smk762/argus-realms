// The chat's coin-spending confirmation (arena/src/chat/mount.js and actions.js), from source, so it needs no build.
import { test } from "node:test";
import assert from "node:assert/strict";
import { review } from "../src/chat/mount.js";
import { ACTIONS } from "../src/chat/actions.js";

const BASE = "http://127.0.0.1:8120";

// The dialog, stubbed: showing it closes it at once with `answer` ("" is what Escape leaves).
function dom(answer) {
  const element = () => {
    const listeners = {};
    return {
      returnValue: answer, append() {}, setAttribute() {}, remove() {},
      addEventListener(type, run) { listeners[type] = run; },
      showModal() { listeners.close(); },
    };
  };
  return { URL: `${BASE}/`, createElement: element, body: element(), getElementById: () => null };
}

async function confirmThenHire(answer) {
  const orders = [];
  globalThis.arenaPage = {
    running: () => true,
    read: async () => ({
      you: 1, results: { 7: "ok" }, players: [{ id: 1, treasury: 100 }, { id: 2, name: "Bot" }],
      bots_for_hire: { 2: { free_in: 0, quotes: { protect: 5 } } },
    }),
    order: async (kind, payload) => { orders.push({ kind, payload }); return { ok: true, id: 7 }; },
  };
  globalThis.document = dom(answer);
  const args = { bot: 2, kind: "protect" };
  try {
    const ok = await review([{ action: "hire", origin: BASE, effect: "irreversible", arguments: args }]);
    const result = await ACTIONS.find((a) => a.name === "hire").execute(args);
    return { ok, result, orders };
  } finally {
    delete globalThis.document;
    delete globalThis.arenaPage;
  }
}

test("a declined confirmation leaves no price behind to spend", async () => {
  const { ok, result, orders } = await confirmThenHire("decline");
  assert.equal(ok, false);
  assert.equal(result.ok, false);
  assert.match(result.reason, /not shown a price/);
  assert.deepEqual(orders, []);
});

test("an accepted confirmation pays the price it showed", async () => {
  const { ok, orders } = await confirmThenHire("confirm");
  assert.equal(ok, true);
  assert.deepEqual(orders, [{ kind: "hire", payload: { bot: 2, kind: "protect", max_price: 5 } }]);
});
