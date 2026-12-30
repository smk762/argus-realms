// The edge-cache key of a request, and the archive versions it may carry. Kept apart from worker.js so it runs in
// plain Node (tests/test_tiles_worker.py).

const VERSIONS_TTL = 60_000; // ms: how long an isolate trusts an area's versions before reading the manifest again
const published = new Map(); // area -> { at, versions: Map<"layer-style", version> }

async function readVersions(bucket, area) {
  const obj = await bucket.get(`${area}/mosaic/manifest.json`);
  const manifest = obj ? await obj.json() : {};
  const versions = new Map();
  for (const s of manifest.styles ?? []) {
    for (const ly of s.layers ?? []) versions.set(`${ly.layer}-${s.name}`, ly.version);
  }
  return versions;
}

/** The published version of one archive (`<layer>-<style>`), or null when the area's manifest names none. Cached per
 * isolate and area for a minute once resolved; in-flight R2 reads are never shared across requests (in Cloudflare
 * Workers, an aborted first request can leave a shared I/O promise unsettled for the whole TTL). A failed read is not
 * kept and rejects, so this request never falls back to a versionless cache key and the next request retries. */
export async function publishedVersion(bucket, area, archive, now = Date.now()) {
  let entry = published.get(area);
  if (!entry || now - entry.at >= VERSIONS_TTL) {
    // Store only resolved data: a cancelled or failed read leaves nothing in the map, so no later request hangs on
    // another request's R2 I/O or falls back to a versionless cache key.
    const versions = await readVersions(bucket, area);
    entry = { at: now, versions };
    published.set(area, entry);
  }
  return entry.versions.get(archive) ?? null;
}

/** Edge-cache URL: the path, plus `v` only when it is `version`, the archive's published one. Any other `v`, and any
 * other query, is ignored, so a client cannot miss the cache (and force an R2 read) by making one up. */
export function cacheUrl(url, version = null) {
  const u = new URL(url);
  const v = u.searchParams.get("v");
  u.search = "";
  u.hash = "";
  if (v !== null && version !== null && v === String(version)) u.searchParams.set("v", v);
  return u.toString();
}
