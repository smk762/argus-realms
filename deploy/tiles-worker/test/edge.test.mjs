import assert from "node:assert/strict";
import { test } from "node:test";
import { cacheUrl, publishedVersion } from "../src/edge.js";

test("a failed manifest read is not cached as no versions", async () => {
  const tile = "https://tiles.example/nz/coast-tolkien/11/1/2.png";
  const manifest = { styles: [{ name: "tolkien", layers: [{ layer: "coast", version: "abc" }] }] };

  let failed = 0;
  const down = { get: async () => { failed++; throw new Error("R2 is down"); } };
  for (let i = 0; i < 5; i++) {
    await assert.rejects(() => publishedVersion(down, "outage", "coast-tolkien", 1_000), /R2 is down/);
  }
  // The rejection is not held for the minute: each request reads the manifest again.
  assert.equal(failed, 5);

  let recoveredReads = 0;
  const back = { get: async () => (recoveredReads++, { json: async () => manifest }) };
  const version = await publishedVersion(back, "outage", "coast-tolkien", 1_000);
  assert.equal(version, "abc");
  assert.equal(recoveredReads, 1);
  assert.equal(cacheUrl(`${tile}?v=abc`, version), `${tile}?v=abc`);

  // Bad JSON is the same failure, and must not stick either.
  const bad = { get: async () => ({ json: async () => { throw new SyntaxError("bad json"); } }) };
  await assert.rejects(() => publishedVersion(bad, "badjson", "coast-tolkien", 1_000), SyntaxError);
  let after = 0;
  const healed = { get: async () => (after++, { json: async () => manifest }) };
  assert.equal(await publishedVersion(healed, "badjson", "coast-tolkien", 1_000), "abc");
  assert.equal(after, 1);
});

test("a numeric manifest version still matches the query string", () => {
  const tile = "https://tiles.example/nz/coast-tolkien/11/1/2.png";
  assert.equal(cacheUrl(`${tile}?v=3`, 3), `${tile}?v=3`);
  assert.equal(cacheUrl(`${tile}?v=3`, "3"), `${tile}?v=3`);
});

test("an unsettled in-flight manifest read does not hang a later request", async () => {
  const manifest = { styles: [{ name: "tolkien", layers: [{ layer: "coast", version: "abc" }] }] };
  const hung = { get: () => new Promise(() => {}) };
  const healthy = { get: async () => ({ json: async () => manifest }) };
  // First request starts an R2 read that never settles (e.g. cancelled Worker request).
  publishedVersion(hung, "aborted-area", "coast-tolkien", 1_000);
  // A second request for the same area must do its own read instead of awaiting the dead promise.
  let timer;
  const version = await Promise.race([
    publishedVersion(healthy, "aborted-area", "coast-tolkien", 1_000),
    new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error("hung on dead in-flight promise")), 500);
    }),
  ]).finally(() => clearTimeout(timer));
  assert.equal(version, "abc");
});
