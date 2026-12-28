// The confirmation test in chat.test.mjs stands in a document so mount.review can read document.URL.
// That stand-in must not outlive the test: a later test in the same process would otherwise see a document.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const chatTest = join(dirname(fileURLToPath(import.meta.url)), "chat.test.mjs");
const MARKER = 'assert.match((await actions.reviewDetails("hire"';

// The tail of the confirmation test, from just after the last reviewDetails check through its closing.
// Running that tail (with mount.review stubbed) is the leak: on an unrestored assignment, document stays set.
function documentBlock(src) {
  const assign = src.indexOf("globalThis.document =");
  assert.ok(assign > 0, "confirmation test should assign globalThis.document");
  const marker = src.lastIndexOf(MARKER, assign);
  assert.ok(marker >= 0 && marker < assign, "document assignment should follow the hire refusal check");
  const start = src.indexOf("\n", marker) + 1;
  const end = src.indexOf("\n});", start);
  assert.ok(end > start, "could not find the end of the confirmation test");
  return src.slice(start, end);
}

test("the confirmation test restores globalThis.document", async () => {
  const block = documentBlock(readFileSync(chatTest, "utf8"));
  const run = new (Object.getPrototypeOf(async function () {}).constructor)("BASE", "a", "mount", "assert", block);
  const BASE = "http://127.0.0.1:8120";
  const a = { place: "abc" };
  const mount = { review: async () => { throw new Error("not one of your cities"); } };
  const sentinel = { URL: "http://kept.example/" };

  const hadDocument = Object.hasOwn(globalThis, "document");
  const original = globalThis.document;
  globalThis.document = sentinel;
  try {
    await run(BASE, a, mount, assert);
    assert.equal(globalThis.document, sentinel, "confirmation test did not restore the previous document");
    delete globalThis.document;
    await run(BASE, a, mount, assert);
    assert.equal(Object.hasOwn(globalThis, "document"), false, "confirmation test leaked globalThis.document");
  } finally {
    if (hadDocument) globalThis.document = original;
    else delete globalThis.document;
  }
});
