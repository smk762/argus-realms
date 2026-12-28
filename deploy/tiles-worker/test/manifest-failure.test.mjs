import assert from "node:assert/strict";
import { test } from "node:test";
import worker from "../src/worker.js";

test("a failed manifest read does not read from or write to the bare-URL edge-cache entry", async () => {
  const bareUrl = "https://tiles.example/aus/coast-tolkien/11/1/2.png";
  const stale = new Response("stale", { status: 200 });
  const store = new Map([[bareUrl, stale]]);
  const cacheOps = [];
  globalThis.caches = {
    default: {
      match: async (k) => {
        cacheOps.push(["match", k.url]);
        return store.get(k.url)?.clone();
      },
      put: async (k, res) => {
        cacheOps.push(["put", k.url]);
        store.set(k.url, res);
      },
    },
  };

  let manifestOk = false;
  const manifest = { styles: [{ name: "tolkien", layers: [{ layer: "coast", version: "abc" }] }] };
  const MAPS = {
    get: async (key) => {
      if (key.endsWith("manifest.json")) {
        if (!manifestOk) throw new Error("R2 is down");
        return { json: async () => manifest };
      }
      return null;
    },
  };

  const get = async (url) => {
    const waits = [];
    const res = await worker.fetch(new Request(url), { MAPS }, { waitUntil: (p) => waits.push(p) });
    await Promise.all(waits);
    return res;
  };

  await assert.rejects(() => get(`${bareUrl}?v=abc`), /R2 is down/);
  assert.deepEqual(cacheOps, []);
  assert.equal(await store.get(bareUrl).clone().text(), "stale");

  manifestOk = true;
  const recovered = await get(`${bareUrl}?v=abc`);
  assert.equal(recovered.status, 404);
  assert.deepEqual(cacheOps, [
    ["match", `${bareUrl}?v=abc`],
    ["put", `${bareUrl}?v=abc`],
  ]);
  assert.equal(await store.get(bareUrl).clone().text(), "stale");
});
