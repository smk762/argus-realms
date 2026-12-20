// Atlas tile server: serves the painted mosaics kept in R2 (too many tiles for Cloudflare Pages, and Pages serves
// no range requests) as plain z/x/y PNGs, so the Atlas page draws them like any other area.
//
//   GET /<area>/manifest.json            the area's manifest (scripts/remote_area.py writes it beside the mosaics)
//   GET /<area>/labels.geojson           its place names, every layer merged
//   GET /<area>/<layer>-<style>/<z>/<x>/<y>.png   one tile of <area>/mosaic/<layer>-<style>.pmtiles
//
// Only those names under <area>/mosaic/ are ever read: the raw chunks in the same bucket stay private. A tile the
// archive doesn't hold (open sea, land not baked yet) is a 204, which browsers don't log as a failed request; an
// archive that isn't published, or any other path, is a 404. Responses are cached at the edge; the page adds each archive's version (?v=) to its
// tile URLs, so a re-published mosaic is seen at once, and the pmtiles reader drops a cached header when the
// object's etag changes.
import { EtagMismatch, PMTiles, ResolvedValueCache } from "pmtiles";
import { cacheUrl, publishedVersion } from "./edge.js";

const AREAS = new Set(["aus"]);
const TILE = /^\/([a-z]+)\/(coast|inland)-([a-z]+)\/(\d{1,2})\/(\d{1,7})\/(\d{1,7})\.png$/;
const FILE = /^\/([a-z]+)\/(manifest\.json|labels\.geojson)$/;
const TILE_TTL = 86400; // a day, as Atlas's own tiles; ?v= changes with every publish
const FILE_TTL = 300; // the manifest says which archives exist and their versions

const CORS = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS" };

/** Parse a request path: what it asks for, or null for anything else (a 404 that never touches R2). */
export function route(path) {
  let m = TILE.exec(path);
  if (m) {
    const [, area, layer, style, z, x, y] = m;
    const [zi, xi, yi] = [Number(z), Number(x), Number(y)];
    if (!AREAS.has(area) || zi > 22 || xi >= 2 ** zi || yi >= 2 ** zi) return null;
    return { kind: "tile", area, archive: `${layer}-${style}`, key: `${area}/mosaic/${layer}-${style}.pmtiles`, z: zi, x: xi, y: yi };
  }
  m = FILE.exec(path);
  if (m && AREAS.has(m[1])) return { kind: "file", key: `${m[1]}/mosaic/${m[2]}` };
  return null;
}

/** A pmtiles Source over an R2 object, read in ranges. */
class R2Source {
  constructor(bucket, key) {
    this.bucket = bucket;
    this.key = key;
  }
  getKey() {
    return this.key;
  }
  async getBytes(offset, length, _signal, etag) {
    const obj = await this.bucket.get(this.key, {
      range: { offset, length },
      onlyIf: etag ? { etagMatches: etag } : undefined,
    });
    if (!obj) throw new Missing(this.key);
    if (!("body" in obj)) throw new EtagMismatch(); // the archive was replaced since its header was read
    return { data: await obj.arrayBuffer(), etag: obj.etag };
  }
}

class Missing extends Error {}

// Per isolate: an archive's header and directories are read once, not on every tile.
const cache = new ResolvedValueCache(64, true);
const archives = new Map();
const archive = (bucket, key) => {
  if (!archives.has(key)) archives.set(key, new PMTiles(new R2Source(bucket, key), cache));
  return archives.get(key);
};

const reply = (body, status, type, ttl) =>
  new Response(body, {
    status,
    headers: { ...CORS, "Content-Type": type, "Cache-Control": `public, max-age=${ttl}` },
  });

const ABOUT = `Atlas tile server: the painted maps of https://atlas.dragonhound.dev that are too big for static hosting.

  /aus/manifest.json                        the area's styles and layers
  /aus/labels.geojson                       its place names
  /aus/<layer>-<style>/<z>/<x>/<y>.png      one 256 px tile (layer: coast or inland)

Painted by argus-atlas (https://github.com/smk762/argus-atlas) from Copernicus DEM GLO-30
(© DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018, provided under COPERNICUS by the EU and ESA)
and © OpenStreetMap contributors (ODbL 1.0).
`;

async function serve(req, env) {
  const path = new URL(req.url).pathname;
  if (path === "/") return reply(ABOUT, 200, "text/plain; charset=utf-8", FILE_TTL);
  const r = route(path);
  if (!r) return reply("not found\n", 404, "text/plain", FILE_TTL);
  if (r.kind === "file") {
    const obj = await env.MAPS.get(r.key);
    if (!obj) return reply("not found\n", 404, "text/plain", 60);
    const type = r.key.endsWith(".json") ? "application/json" : "application/geo+json";
    return reply(obj.body, 200, type, FILE_TTL);
  }
  let tile;
  try {
    tile = await archive(env.MAPS, r.key).getZxy(r.z, r.x, r.y);
  } catch (e) {
    if (e instanceof Missing) {
      archives.delete(r.key); // not published yet: ask again next time
      return reply("not found\n", 404, "text/plain", FILE_TTL);
    }
    throw e;
  }
  if (!tile) return new Response(null, { status: 204, headers: { ...CORS, "Cache-Control": `public, max-age=${TILE_TTL}` } });
  return reply(tile.data, 200, "image/png", TILE_TTL);
}

export default {
  async fetch(req, env, ctx) {
    if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: { ...CORS, "Access-Control-Max-Age": "86400" } });
    if (req.method !== "GET" && req.method !== "HEAD") return reply("method not allowed\n", 405, "text/plain", 0);
    const edge = caches.default;
    const url = new URL(req.url);
    const r = route(url.pathname);
    const asked = r?.kind === "tile" ? url.searchParams.get("v") : null;
    const version = asked === null ? null : await publishedVersion(env.MAPS, r.area, r.archive);
    const key = new Request(cacheUrl(req.url, version), { method: "GET" });
    let res = await edge.match(key);
    if (!res) {
      res = await serve(req, env);
      if ([200, 204, 404].includes(res.status)) ctx.waitUntil(edge.put(key, res.clone()));
    }
    res = new Response(req.method === "HEAD" ? null : res.body, res);
    // Not the published version, or one published in the last minute: don't let a browser keep this answer for a day.
    if (asked !== version) res.headers.set("Cache-Control", `public, max-age=${FILE_TTL}`);
    return res;
  },
};
