// "When away: shield" in both clients: the "Shield dropped" toast and the stored flag follow the shield, not the
// request. Runs the clients' own away/back code (sliced out of the files) against stubs, without a browser.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import vm from "node:vm";

const CLIENTS = { web: "../../web/app.js", arena: "../src/app.js" };

async function client(file, { refuse = false, shieldOnReturn = 0 } = {}) {
  const src = await readFile(new URL(file, import.meta.url), "utf8");
  const start = src.indexOf("let autoPaused"), end = src.indexOf("function wireAway");
  assert.ok(start > 0 && end > start, `away code not found in ${file}`);
  const kv = new Map(), toasts = [], orders = [];
  const unit = { user_id: 1, on_map: true, shield: 0, shield_ready_in: 0 };
  const ctx = vm.createContext({
    sid: "s1",
    lastState: { you: 1, tick: 10, paused: false, players: [], units: [unit] },
    $: () => ({ value: "shield" }),
    store: { get: (k) => kv.get(k) ?? null, set: (k, v) => kv.set(k, String(v)), del: (k) => kv.delete(k) },
    toast: (m) => toasts.push(m),
    showReport: () => {},
    order: async (kind, payload) => { orders.push([kind, payload]); },
    api: async (path, body) => {
      if (refuse) throw new Error("shield on cooldown");
      orders.push([body.kind, body.payload]);
      return { id: 1 };
    },
    submitOrder: async (kind, payload) => {
      if (refuse) return { ok: false, reason: "shield on cooldown" };
      orders.push([kind, payload]);
      return { ok: true, id: 1 };
    },
  });
  vm.runInContext(`${src.slice(start, end)}\nglobalThis.flag = () => autoShielded;`, ctx);
  return {
    ctx, kv, toasts, orders,
    async away() { ctx.awayNow(); await new Promise((r) => setTimeout(r)); },
    back() { unit.shield = shieldOnReturn; ctx.backNow(); },
  };
}

for (const [name, file] of Object.entries(CLIENTS)) {
  test(`${name}: a refused shield leaves no flag and no "Shield dropped"`, async () => {
    const c = await client(file, { refuse: true });
    await c.away();
    assert.equal(c.ctx.flag(), false);
    assert.equal(c.kv.has("autoshielded"), false);
    c.back();
    assert.ok(!c.toasts.some((t) => t.startsWith("Shield dropped")), c.toasts.join(" | "));
  });

  test(`${name}: a shield the tick never raised is not reported dropped`, async () => {
    const c = await client(file, { shieldOnReturn: 0 });
    await c.away();
    assert.equal(c.ctx.flag(), true);
    c.back();
    assert.deepEqual(JSON.parse(JSON.stringify(c.orders)), [["shield", { on: true }]]);
    assert.ok(!c.toasts.some((t) => t.startsWith("Shield dropped")), c.toasts.join(" | "));
  });

  test(`${name}: a shield that went up is dropped and reported`, async () => {
    const c = await client(file, { shieldOnReturn: 50 });
    await c.away();
    c.back();
    assert.deepEqual(JSON.parse(JSON.stringify(c.orders)), [["shield", { on: true }], ["shield", { on: false }]]);
    assert.ok(c.toasts.some((t) => t.startsWith("Shield dropped")));
    assert.equal(c.kv.has("autoshielded"), false);
  });
}
