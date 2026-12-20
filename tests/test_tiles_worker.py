"""The tile Worker's edge-cache key (deploy/tiles-worker/src/edge.js), run in Node."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

EDGE = Path(__file__).resolve().parents[1] / "deploy" / "tiles-worker" / "src" / "edge.js"
NODE = shutil.which("node")

SCRIPT = """
import { readFileSync } from "node:fs";
const src = readFileSync(process.argv[1], "utf8");
const { cacheUrl, publishedVersion } = await import("data:text/javascript," + encodeURIComponent(src));
let reads = 0;
const manifest = { styles: [{ name: "tolkien", layers: [{ layer: "coast", version: "abc" }] }] };
const bucket = { get: async () => (reads++, { json: async () => manifest }) };
const tile = "https://tiles.example/aus/coast-tolkien/11/1/2.png";
const key = async (query, now) => cacheUrl(tile + query, await publishedVersion(bucket, "aus", "coast-tolkien", now));
const madeUp = new Set();
for (let i = 0; i < 50; i++) madeUp.add(await key(`?v=${i}`, 1000));
const current = await key("?v=abc&x=1", 1000);
const readsInAMinute = reads;
manifest.styles[0].layers[0].version = "def"; // republished
const later = await key("?v=def", 1000 + 60_000);
let failed = 0;
const down = { get: async () => { failed++; throw new Error("R2 is down"); } };
for (let i = 0; i < 5; i++) await publishedVersion(down, "nz", "coast-tolkien", 1000);
console.log(JSON.stringify({ madeUp: [...madeUp], current, later, readsInAMinute, failed, tile }));
"""


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_only_the_published_version_gets_its_own_cache_entry():
    """Any other `v` shares the plain path's entry: a client can't force an R2 read per request by counting up."""
    cmd = [NODE, "--input-type=module", "-e", SCRIPT, str(EDGE)]
    got = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=60).stdout)
    assert got["madeUp"] == [got["tile"]]
    assert got["current"] == got["tile"] + "?v=abc"
    assert got["later"] == got["tile"] + "?v=def"
    assert got["readsInAMinute"] == 1 and got["failed"] == 1
