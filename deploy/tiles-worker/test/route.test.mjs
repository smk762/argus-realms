import assert from "node:assert/strict";
import { test } from "node:test";
import { cacheUrl } from "../src/edge.js";
import worker, { route } from "../src/worker.js";

test("a tile maps to its archive under <area>/mosaic", () => {
  assert.deepEqual(route("/aus/coast-tolkien/11/1666/1173.png"), {
    kind: "tile", area: "aus", archive: "coast-tolkien", key: "aus/mosaic/coast-tolkien.pmtiles", z: 11, x: 1666, y: 1173,
  });
  assert.equal(route("/aus/inland-pixel/4/14/9.png").key, "aus/mosaic/inland-pixel.pmtiles");
});

test("the manifest and labels are the only other files", () => {
  assert.deepEqual(route("/aus/manifest.json"), { kind: "file", key: "aus/mosaic/manifest.json" });
  assert.deepEqual(route("/aus/labels.geojson"), { kind: "file", key: "aus/mosaic/labels.geojson" });
});

test("the edge cache key keeps the published archive version and drops every other query", () => {
  const tile = "https://tiles.example/aus/coast-tolkien/11/1/2.png";
  assert.equal(cacheUrl(`${tile}?x=1`), cacheUrl(`${tile}?x=2`));
  assert.equal(new URL(cacheUrl(`${tile}?x=1`)).search, "");
  const versioned = cacheUrl(`${tile}?v=abc&x=1`, "abc");
  assert.equal(new URL(versioned).searchParams.get("v"), "abc");
  assert.equal(new URL(versioned).searchParams.get("x"), null);
  assert.equal(versioned, cacheUrl(`${tile}?x=9&v=abc`, "abc"));
  assert.equal(cacheUrl(`${tile}?v=made-up`, "abc"), cacheUrl(tile));
  assert.equal(cacheUrl(`${tile}?v=`, null), cacheUrl(tile));
});

test("nothing else in the bucket is reachable", () => {
  for (const p of [
    "/aus/coast/tolkien/tolkien-11-1666-1173/job.json", // raw chunks stay private
    "/aus/mosaic/coast-tolkien.pmtiles",
    "/aus/coast-tolkien.json",
    "/nz/coast-tolkien/1/0/0.png", // unknown area
    "/aus/other-tolkien/1/0/0.png", // unknown layer
    "/aus/coast-../1/0/0.png",
    "/aus/coast-tolkien/3/8/0.png", // x out of range at z3
    "/aus/coast-tolkien/23/0/0.png",
    "/aus/manifest.json/../x",
    "/",
  ]) assert.equal(route(p), null, p);
});

test("made-up versions share one cache entry, and only the published one is kept for a day", async () => {
  const store = new Map();
  globalThis.caches = { default: {
    match: async (k) => store.get(k.url)?.clone(),
    put: async (k, res) => void store.set(k.url, res),
  } };
  const reads = [];
  const manifest = { styles: [{ name: "tolkien", layers: [{ layer: "coast", version: "abc" }] }] };
  const MAPS = { get: async (key) => {
    reads.push(key);
    return key.endsWith("manifest.json") ? { json: async () => manifest } : null; // the archive itself: a 404
  } };
  const get = async (v) => {
    const waits = [];
    const req = new Request(`https://tiles.example/aus/coast-tolkien/11/1/2.png?v=${v}`);
    const res = await worker.fetch(req, { MAPS }, { waitUntil: (p) => waits.push(p) });
    await Promise.all(waits);
    return res;
  };
  for (let i = 0; i < 20; i++) assert.equal((await get(`made-up-${i}`)).headers.get("Cache-Control"), "public, max-age=300");
  assert.equal(store.size, 1);
  assert.equal(reads.length, 2); // the manifest and the archive, once each
  assert.equal((await get("abc")).status, 404);
  assert.deepEqual([...store.keys()].map((k) => new URL(k).search), ["", "?v=abc"]);
});
