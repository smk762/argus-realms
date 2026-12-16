// jumpTo cancels in-flight tiles. Chromium reports those as net::ERR_ABORTED. That is the map
// dropping a tile it no longer needs, not a tile that failed to load, so tiles.mjs must not count it.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const src = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "tiles.mjs"), "utf8");
const handler = src.slice(src.indexOf('page.on("requestfailed"'), src.indexOf('page.on("response"'));

test("an aborted tile request is not counted as a failure", () => {
  // The push is guarded by the abort check, on the same line, so an aborted tile never reaches failures.
  const record = handler.split("\n").find((line) => line.includes("failures.push"));
  assert.ok(record, "requestfailed records failures");
  assert.match(record, /why !== "net::ERR_ABORTED"\) failures\.push/);
});
