import assert from "node:assert/strict";
import { test } from "node:test";
import { cacheUrl, publishedVersion } from "../src/edge.js";

test("a failed manifest read is not cached as no versions", async () => {
  const tile = "https://tiles.example/nz/coast-tolkien/11/1/2.png";
  const manifest = { styles: [{ name: "tolkien", layers: [{ layer: "coast", version: "abc" }] }] };

  let failed = 0;
  const down = { get: async () => { failed++; throw new Error("R2 is down"); } };
  for (let i = 0; i < 5; i++) {
    const version = await publishedVersion(down, "outage", "coast-tolkien", 1_000);
    assert.equal(version, null);
    assert.equal(cacheUrl(`${tile}?v=abc`, version), cacheUrl(tile));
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
  assert.equal(await publishedVersion(bad, "badjson", "coast-tolkien", 1_000), null);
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
