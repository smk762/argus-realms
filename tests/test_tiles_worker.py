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
console.log(JSON.stringify({ madeUp: [...madeUp], current, later, readsInAMinute, tile }));
"""

# A rejecting manifest read must reject rather than fall back to "no versions", and the next call reads again.
FAILURE = """
import { readFileSync } from "node:fs";
const src = readFileSync(process.argv[1], "utf8");
const { cacheUrl, publishedVersion } = await import("data:text/javascript," + encodeURIComponent(src));
const tile = "https://tiles.example/nz/coast-tolkien/11/1/2.png";
const manifest = { styles: [{ name: "tolkien", layers: [{ layer: "coast", version: "abc" }] }] };
let failed = 0;
const down = { get: async () => { failed++; throw new Error("R2 is down"); } };
const missed = [];
for (let i = 0; i < 5; i++) {
  try {
    await publishedVersion(down, "nz", "coast-tolkien", 1000);
  } catch (err) {
    missed.push(err.message);
  }
}
let recoveredReads = 0;
const back = { get: async () => (recoveredReads++, { json: async () => manifest }) };
const recovered = await publishedVersion(back, "nz", "coast-tolkien", 1000);
const recoveredKey = cacheUrl(tile + "?v=abc", recovered);
console.log(JSON.stringify({ failed, missed, recovered, recoveredReads, recoveredKey, tile }));
"""


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_only_the_published_version_gets_its_own_cache_entry():
    """Any other `v` shares the plain path's entry: a client can't force an R2 read per request by counting up."""
    cmd = [NODE, "--input-type=module", "-e", SCRIPT, str(EDGE)]
    got = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=60).stdout)
    assert got["madeUp"] == [got["tile"]]
    assert got["current"] == got["tile"] + "?v=abc"
    assert got["later"] == got["tile"] + "?v=def"
    assert got["readsInAMinute"] == 1


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_failed_manifest_read_is_not_cached_as_no_versions():
    """A rejecting manifest read rejects instead of stripping `v`, and the next request reads it again."""
    cmd = [NODE, "--input-type=module", "-e", FAILURE, str(EDGE)]
    got = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=60).stdout)
    assert got["failed"] == 5
    assert got["missed"] == ["R2 is down"] * 5
    assert got["recovered"] == "abc"
    assert got["recoveredReads"] == 1
    assert got["recoveredKey"] == got["tile"] + "?v=abc"


NUMERIC = """
import { readFileSync } from "node:fs";
const src = readFileSync(process.argv[1], "utf8");
const { cacheUrl } = await import("data:text/javascript," + encodeURIComponent(src));
const tile = "https://tiles.example/nz/coast-tolkien/11/1/2.png";
console.log(JSON.stringify({
  numeric: cacheUrl(tile + "?v=3", 3),
  text: cacheUrl(tile + "?v=3", "3"),
  tile,
}));
"""


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_numeric_manifest_version_still_matches_the_query_string():
    """searchParams `v` is always a string; a JSON number version must still key the cache."""
    cmd = [NODE, "--input-type=module", "-e", NUMERIC, str(EDGE)]
    got = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=60).stdout)
    assert got["numeric"] == got["tile"] + "?v=3"
    assert got["text"] == got["tile"] + "?v=3"


INFLIGHT = """
import { readFileSync } from "node:fs";
const src = readFileSync(process.argv[1], "utf8");
const { publishedVersion } = await import("data:text/javascript," + encodeURIComponent(src));
const manifest = { styles: [{ name: "tolkien", layers: [{ layer: "coast", version: "abc" }] }] };
const hung = { get: () => new Promise(() => {}) };
const healthy = { get: async () => ({ json: async () => manifest }) };
publishedVersion(hung, "nz", "coast-tolkien", 1000);
let timer;
const version = await Promise.race([
  publishedVersion(healthy, "nz", "coast-tolkien", 1000),
  new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error("hung on in-flight promise")), 500);
  }),
]).finally(() => clearTimeout(timer));
process.stdout.write(JSON.stringify({ version }) + "\\n", () => process.exit(0));
"""


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_an_unsettled_in_flight_read_does_not_hang_a_later_request():
    """A cancelled Worker request's pending R2 promise must not be cached and block later requests."""
    cmd = [NODE, "--input-type=module", "-e", INFLIGHT, str(EDGE)]
    got = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=60).stdout)
    assert got["version"] == "abc"
