// Confirmation prices must stay bound to the specific dialog that showed them, even when two reviews
// overlap for the same action and arguments. Exercises the real mount.review() entry point.
import { test } from "node:test";
import assert from "node:assert/strict";
import * as actions from "../src/chat/actions.js";
const { ACTIONS, reviewDetails } = actions;
import { review } from "../src/chat/mount.js";

const BASE = "http://127.0.0.1:8120";

function makeElement(tag, dialogs, { failShowModal = false } = {}) {
  const listeners = new Map();
  const el = {
    tagName: tag.toUpperCase(),
    children: [],
    className: "",
    textContent: "",
    returnValue: "",
    removed: false,
    setAttribute() {},
    append(...nodes) { this.children.push(...nodes); },
    addEventListener(type, fn) { (listeners.get(type) || listeners.set(type, []).get(type)).push(fn); },
    click() { for (const fn of listeners.get("click") || []) fn(); },
    close(val) {
      this.returnValue = val;
      for (const fn of listeners.get("close") || []) fn();
    },
    remove() { this.removed = true; },
    showModal() {
      if (failShowModal) throw new Error("dialog failed to open");
      dialogs.push(this);
    },
    focus() {},
  };
  return el;
}

const buttonsOf = (d) => d.children.find((c) => c.className === "buttons").children;

function withHarness({ quote = () => 10, failShowModal = false, readState } = {}, fn) {
  return async () => {
    const submitted = [];
    const dialogs = [];
    const appended = [];
    const hadPage = Object.hasOwn(globalThis, "arenaPage");
    const prevPage = globalThis.arenaPage;
    const hadDoc = Object.hasOwn(globalThis, "document");
    const prevDoc = globalThis.document;

    globalThis.document = {
      URL: `${BASE}/`,
      createElement: (tag) => makeElement(tag, dialogs, { failShowModal }),
      body: { append(...nodes) { appended.push(...nodes); } },
      getElementById: () => null,
    };
    globalThis.arenaPage = {
      running: () => true,
      read: async (verb) => {
        if (verb === "state") {
          if (readState) return readState(submitted);
          return {
            you: 1,
            players: [{ id: 1, name: "You", treasury: 100 }, { id: 2, name: "Jackal", bot: true }],
            bots_for_hire: { 2: { quotes: { guard: quote() }, free_in: 0 } },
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
      await fn({ submitted, dialogs, appended });
    } finally {
      if (hadPage) globalThis.arenaPage = prevPage;
      else delete globalThis.arenaPage;
      if (hadDoc) globalThis.document = prevDoc;
      else delete globalThis.document;
    }
  };
}

test("overlapping mount.review dialogs bind max_price to the confirmed dialog", async () => {
  let currentQuote = 10;
  await withHarness({ quote: () => currentQuote }, async ({ submitted, dialogs }) => {
    const hire = ACTIONS.find((a) => a.name === "hire").execute;
    const item = { action: "hire", origin: BASE, effect: "irreversible", arguments: { bot: 2, kind: "guard" } };
    // Dialog 1 opens at 10.0 coins.
    const r1 = review([item]);
    while (dialogs.length < 1) await new Promise((r) => setTimeout(r, 5));

    // While Dialog 1 is still open, price rises to 15.0 and Dialog 2 opens.
    currentQuote = 15;
    const r2 = review([item]);
    while (dialogs.length < 2) await new Promise((r) => setTimeout(r, 5));

    // Player declines Dialog 2 (15.0) and confirms Dialog 1 (10.0).
    buttonsOf(dialogs[1])[1].click(); // decline dialog 2
    assert.equal(await r2, false);
    buttonsOf(dialogs[0])[0].click(); // confirm dialog 1
    assert.equal(await r1, true);

    const res = await hire({ bot: 2, kind: "guard" });
    assert.equal(res.ok, true, `expected confirmed hire to succeed, got: ${JSON.stringify(res)}`);
    assert.deepEqual(submitted, [{ kind: "hire", payload: { bot: 2, kind: "guard", max_price: 10 } }]);
  })();
});

test("an unconfirmed open dialog cannot be spent directly or stolen by a price-less error dialog", async () => {
  let calls = 0;
  await withHarness({
    readState: (submitted) => {
      calls += 1;
      if (calls === 2) throw new Error("transient state read failure");
      return {
        you: 1,
        players: [{ id: 1, name: "You", treasury: 100 }, { id: 2, name: "Jackal", bot: true }],
        bots_for_hire: { 2: { quotes: { guard: 50 }, free_in: 0 } },
        results: Object.fromEntries(submitted.map((_, i) => [String(i + 1), "ok"])),
      };
    },
  }, async ({ submitted, dialogs }) => {
    const hire = ACTIONS.find((a) => a.name === "hire").execute;
    const item = { action: "hire", origin: BASE, effect: "irreversible", arguments: { bot: 2, kind: "guard" } };

    // Dialog 1 opens at 50 coins and remains unconfirmed.
    const r1 = review([item]);
    while (dialogs.length < 1) await new Promise((r) => setTimeout(r, 5));

    // Direct execute while Dialog 1 is open must not consume Dialog 1's unconfirmed price.
    const direct = await hire({ bot: 2, kind: "guard" });
    assert.equal(direct.ok, false);
    assert.deepEqual(submitted, []);

    // Dialog 2 fails to read state, so it shows no price and has no reviewId.
    const r2 = review([item]);
    while (dialogs.length < 2) await new Promise((r) => setTimeout(r, 5));
    buttonsOf(dialogs[1])[0].click(); // player clicks confirm on price-less Dialog 2
    assert.equal(await r2, false, "confirming a dialog with no shown price must not approve spending");

    // Dialog 1 is still intact: confirming it afterwards spends its confirmed 50-coin price.
    buttonsOf(dialogs[0])[0].click();
    assert.equal(await r1, true);
    const res = await hire({ bot: 2, kind: "guard" });
    assert.equal(res.ok, true);
    assert.deepEqual(submitted, [{ kind: "hire", payload: { bot: 2, kind: "guard", max_price: 50 } }]);
  })();
});

test("confirmReview rejects forged ids and double-confirm replays", async () => {
  await withHarness({ quote: () => 12 }, async ({ submitted }) => {
    const hire = ACTIONS.find((a) => a.name === "hire").execute;
    const args = { bot: 2, kind: "guard" };
    const shown = await reviewDetails("hire", args);
    assert.equal(typeof shown.reviewId, "symbol");

    // Forged / non-matching tokens must never confirm.
    assert.equal(actions.confirmReview(undefined), false);
    assert.equal(actions.confirmReview(null), false);
    assert.equal(actions.confirmReview(1), false);
    assert.equal(actions.confirmReview("1"), false);
    assert.equal(actions.confirmReview(Symbol("review")), false);
    assert.equal((await hire(args)).ok, false);

    // Real confirmation succeeds once; replaying the same reviewId returns false and cannot spend twice.
    assert.equal(actions.confirmReview(shown.reviewId), true);
    assert.equal(actions.confirmReview(shown.reviewId), false);

    const first = await hire(args);
    assert.equal(first.ok, true);
    assert.deepEqual(submitted, [{ kind: "hire", payload: { bot: 2, kind: "guard", max_price: 12 } }]);

    const second = await hire(args);
    assert.equal(second.ok, false);
    assert.equal(submitted.length, 1);
  })();
});

test("non-numeric, non-finite, or negative prices are refused and never sent as max_price", async () => {
  for (const badPrice of [NaN, Infinity, -Infinity, -5, "10", undefined, null]) {
    await withHarness({ quote: () => badPrice }, async ({ submitted }) => {
      const hire = ACTIONS.find((a) => a.name === "hire").execute;
      const d = await reviewDetails("hire", { bot: 2, kind: "guard" });
      assert.ok(d.refusal, `expected refusal for bad price ${String(badPrice)}`);
      assert.equal(d.reviewId, undefined);
      assert.equal((await hire({ bot: 2, kind: "guard" })).ok, false);
      assert.deepEqual(submitted, []);
    })();
  }
});

test("failed showModal cleans up both the dialog element and the pending review", async () => {
  await withHarness({ quote: () => 20, failShowModal: true }, async ({ submitted, appended }) => {
    const hire = ACTIONS.find((a) => a.name === "hire").execute;
    const item = { action: "hire", origin: BASE, effect: "irreversible", arguments: { bot: 2, kind: "guard" } };
    await assert.rejects(review([item]), /dialog failed to open/);
    assert.equal(appended.length, 1);
    assert.equal(appended[0].removed, true, "orphaned dialog element must be removed");
    assert.equal((await hire({ bot: 2, kind: "guard" })).ok, false);
    assert.deepEqual(submitted, []);
  })();
});

test("stale unconsumed approvals expire so they cannot poison a later dialog", async () => {
  let currentQuote = 100;
  const realNow = Date.now;
  let fakeNow = 1_000_000;
  Date.now = () => fakeNow;
  try {
    await withHarness({ quote: () => currentQuote }, async ({ submitted }) => {
      const hire = ACTIONS.find((a) => a.name === "hire").execute;
      const args = { bot: 2, kind: "guard" };
      const oldDialog = await reviewDetails("hire", args);
      assert.equal(actions.confirmReview(oldDialog.reviewId), true);

      // Advance past APPROVED_TTL_MS without executing the old order.
      fakeNow += 60_000;
      currentQuote = 10;
      const newDialog = await reviewDetails("hire", args);
      assert.equal(actions.confirmReview(newDialog.reviewId), true);

      const res = await hire(args);
      assert.equal(res.ok, true);
      assert.deepEqual(submitted, [{ kind: "hire", payload: { bot: 2, kind: "guard", max_price: 10 } }]);
    })();
  } finally {
    Date.now = realNow;
  }
});

test("abandoned pending reviews are bounded so memory cannot grow unboundedly", async () => {
  await withHarness({ quote: () => 7 }, async () => {
    const ids = [];
    for (let i = 0; i < 80; i++) {
      const d = await reviewDetails("hire", { bot: 2, kind: "guard" });
      ids.push(d.reviewId);
    }
    // Earliest abandoned reviews were evicted; the newest remains confirmable.
    assert.equal(actions.confirmReview(ids[0]), false);
    assert.equal(actions.confirmReview(ids.at(-1)), true);
    // Clean up approved entry so later tests see a clean slate.
    actions.discardReview("hire", { bot: 2, kind: "guard" });
  })();
});
