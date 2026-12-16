import assert from "node:assert/strict";
import { test } from "node:test";
import { route } from "../src/worker.js";

test("a tile maps to its archive under <area>/mosaic", () => {
  assert.deepEqual(route("/aus/coast-tolkien/11/1666/1173.png"), {
    kind: "tile", key: "aus/mosaic/coast-tolkien.pmtiles", z: 11, x: 1666, y: 1173,
  });
  assert.equal(route("/aus/inland-pixel/4/14/9.png").key, "aus/mosaic/inland-pixel.pmtiles");
});

test("the manifest and labels are the only other files", () => {
  assert.deepEqual(route("/aus/manifest.json"), { kind: "file", key: "aus/mosaic/manifest.json" });
  assert.deepEqual(route("/aus/labels.geojson"), { kind: "file", key: "aus/mosaic/labels.geojson" });
});

test("the edge cache key keeps the archive version and drops every other query", async () => {
  const { cacheUrl } = await import("../src/worker.js");
  assert.equal(typeof cacheUrl, "function");
  const tile = "https://tiles.example/aus/coast-tolkien/11/1/2.png";
  assert.equal(cacheUrl(`${tile}?x=1`), cacheUrl(`${tile}?x=2`));
  assert.equal(new URL(cacheUrl(`${tile}?x=1`)).search, "");
  const versioned = cacheUrl(`${tile}?v=abc&x=1`);
  assert.equal(new URL(versioned).searchParams.get("v"), "abc");
  assert.equal(new URL(versioned).searchParams.get("x"), null);
  assert.equal(cacheUrl(`${tile}?v=abc&x=1`), cacheUrl(`${tile}?x=9&v=abc`));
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
