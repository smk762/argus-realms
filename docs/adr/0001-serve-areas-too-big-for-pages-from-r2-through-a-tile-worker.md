---
status: accepted
date: 2026-12-10
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [atlas, hosting, tiles]
---

# 0001. Serve Atlas areas too big for Pages from R2 through a tile Worker

## Context and problem

Atlas is a static site on Cloudflare Pages, and its tiles are exported into the deployment as `z/x/y.png` folders.
Pages caps a deployment at 20,000 files and serves no HTTP range requests, so a PMTiles archive can't be read from it
either (docs/deploy.md "Cloudflare Pages limits"). Three areas in seven styles came to about 9,000 files.

The Australian coast is 2,097 z11 chunks in each of three styles, about 62,000 tiles per style. An inland layer and
four more styles are being baked. Its mosaics already live in the R2 bucket `argus-realms-maps`, where the bake queue
publishes them (`aus/mosaic/<layer>-<style>.pmtiles`). None of it fits the static export.

## Decision drivers

- The Pages limits above, which `build_static.py` `check_limits` enforces.
- The bake queue publishes a layer as it grows, so the page should show new layers without a rebuild.
- The bucket also holds every raw chunk and the old home bakes, which must not become public.
- R2 has no egress fees.

## Considered options

1. **A Cloudflare Worker in front of the private bucket** (`deploy/tiles-worker`). It reads the PMTiles archives in
   ranges with the `pmtiles` library and serves `z/x/y.png`, so the page draws them like its own tiles.
2. **A public R2 custom domain read by `pmtiles.js` in the page.** Rejected: it adds a library and a CSP entry to
   Atlas, and the whole bucket, raw chunks included, would have to be public, or the mosaics copied to a second bucket.
3. **A separate viewer page for Australia.** Rejected: it splits Atlas in two, and it still needs one of the above.

## Decision

An Atlas area too big for Pages is a **remote area**. It has an `AREA_INFO` entry with `remote` (the Worker URL), is
listed in the Makefile's `REMOTE_AREAS` (no export, pack or sea mask) and adds its tile server to `connect-src`.

- The Worker (`atlas-tiles`, https://tiles.dragonhound.dev) answers only `/<area>/<layer>-<style>/<z>/<x>/<y>.png`,
  `/<area>/manifest.json` and `/<area>/labels.geojson`, from `<area>/mosaic/` in the bucket. Its `route()` and
  `deploy/tiles-worker/test/route.test.mjs` pin that. A tile an archive doesn't hold is a 204, and anything else is a 404.
- `python -m atlas_realms.remote <area>` writes the manifest (styles, layers, a version per archive, and the bake
  summary from every chunk's `job.json`) and the merged place names. The page reads the manifest when the area is
  chosen, so a layer published later shows without a rebuild.
- A remote area is not held to the docs' build (`check_sync`): its manifest names the argus-atlas build of each
  bake, and "How it was made" shows it.

## Consequences

- Good: an area of any size ships without touching the Pages limits. The bucket stays private, and the queue's own
  publishes reach the page.
- Bad: a runtime dependency on `pmtiles` (4.5.0) in the Worker, and Worker invocations are billed per request, edge
  cache hits included (100,000 a day on the free plan, then the paid plan).
- Bad: a remote area has no sea mask yet, so its painted sea shows out to the chunks' edge.
- Bad: the Worker is deployed by hand (`npx wrangler deploy`), not by CI.

## When to revisit

When Worker requests outgrow the free plan, when Pages gains range requests or higher limits, or when an area needs a
sea mask, which the Worker or the export would then have to apply.

## Sources

- smk762/argus-realms#76 (this change), `docs/deploy.md` "Cloudflare Pages limits" and "Areas served from R2".
- `arena/test/no-range.test.mjs` and INVARIANTS.md: the same no-range-requests limit for the arena.
