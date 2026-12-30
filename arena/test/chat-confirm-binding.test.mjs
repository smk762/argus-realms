// Confirmation prices must stay bound to the specific dialog that showed them, even when two reviews
// overlap for the same action and arguments. Exercises the real mount.review() entry point.
import { test } from "node:test";
import assert from "node:assert/strict";
import { ACTIONS } from "../src/chat/actions.js";
import { review } from "../src/chat/mount.js";

function makeElement(tag, dialogs) {
  const listeners = new Map();
  const el = {
    tagName: tag.toUpperCase(),
    children: [],
    className: "",
    textContent: "",
    returnValue: "",
    setAttribute() {},
    append(...nodes) { this.children.push(...nodes); },
    addEventListener(type, fn) { (listeners.get(type) || listeners.set(type, []).get(type)).push(fn); },
    click() { for (const fn of listeners.get("click") || []) fn(); },
    close(val) {
      this.returnValue = val;
      for (const fn of listeners.get("close") || []) fn();
    },
    remove() {},
    showModal() { dialogs.push(this); },
    focus() {},
  };
  return el;
}

test("overlapping mount.review dialogs bind max_price to the confirmed dialog", async () => {
  const hire = ACTIONS.find((a) => a.name === "hire").execute;
  const submitted = [];
  const dialogs = [];
  let quote = 10;
  const BASE = "http://127.0.0.1:8120";
  const hadPage = Object.hasOwn(globalThis, "arenaPage");
  const prevPage = globalThis.arenaPage;
  const hadDoc = Object.hasOwn(globalThis, "document");
  const prevDoc = globalThis.document;

  globalThis.document = {
    URL: `${BASE}/`,
    createElement: (tag) => makeElement(tag, dialogs),
    body: { append() {} },
    getElementById: () => null,
  };
  globalThis.arenaPage = {
    running: () => true,
    read: async (verb) => {
      if (verb === "state") {
        return {
          you: 1,
          players: [{ id: 1, name: "You", treasury: 100 }, { id: 2, name: "Jackal", bot: true }],
          bots_for_hire: { 2: { quotes: { guard: quote }, free_in: 0 } },
          results: Object.fromEntries(submitted.map((_, i) => [String(i + 1), "ok"])),
        };
      }
      throw new Error(`unexpected verb: ${verb}`);
    },
    order: async (kind, payload) => {
      submitted.push({ kind, payload });
      return { ok: true, id: submitted.length };
    },
  };

  try {
    const item = { action: "hire", origin: BASE, effect: "irreversible", arguments: { bot: 2, kind: "guard" } };
    // Dialog 1 opens at 10.0 coins.
    const r1 = review([item]);
    while (dialogs.length < 1) await new Promise((r) => setTimeout(r, 5));

    // While Dialog 1 is still open, price rises to 15.0 and Dialog 2 opens.
    quote = 15;
    const r2 = review([item]);
    while (dialogs.length < 2) await new Promise((r) => setTimeout(r, 5));

    // Player declines Dialog 2 (15.0) and confirms Dialog 1 (10.0).
    const buttonsOf = (d) => d.children.find((c) => c.className === "buttons").children;
    buttonsOf(dialogs[1])[1].click(); // decline dialog 2
    assert.equal(await r2, false);
    buttonsOf(dialogs[0])[0].click(); // confirm dialog 1
    assert.equal(await r1, true);

    const res = await hire({ bot: 2, kind: "guard" });
    assert.equal(res.ok, true, `expected confirmed hire to succeed, got: ${JSON.stringify(res)}`);
    assert.deepEqual(submitted, [{ kind: "hire", payload: { bot: 2, kind: "guard", max_price: 10 } }]);
  } finally {
    if (hadPage) globalThis.arenaPage = prevPage;
    else delete globalThis.arenaPage;
    if (hadDoc) globalThis.document = prevDoc;
    else delete globalThis.document;
  }
});
