# Changelog

Notable changes to `atlas-realms`: the Realms arena (https://realms.dragonhound.dev), Atlas
(https://atlas.dragonhound.dev) and the shared world, which isn't hosted yet. Versions come from git tags via
`hatch-vcs`. The format is [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). A user-facing PR adds a line under
`[Unreleased]`; a release renames that section, and the release workflow publishes it as the GitHub Release's notes.

## [Unreleased]

## [0.4.0] - 2026-12-28

### Security

- **An arena save is plain JSON**, checked field by field. It was a Python pickle behind a restricted loader. **A game
  saved by an earlier version starts over.**
- The tick worker's proxy stops reading one side while the other is slow, so a stalled peer can't use up its memory.
- The local solo API's answers are not cached or sent on as a `Referer`: the game's id in the URL is all it takes to
  play it.

### Fixed

- The shared world's tick worker (`--loop`) keeps trying when the database is down as it starts, where it exited. After
  a failed tick it rolls back, so one bad statement no longer fails every tick after it.
- A bought city is never the buyer's capital.
- A unit that stops hunting stops following its target too.
- A deleted player's units, cities and claims no longer load into the world.
- The tile Worker reads the manifest again after a failed read. For up to a minute it served every archive as if it had
  no published version.
- In the arena chat, saying no to a purchase forgets its price.
- A place name whose geometry is malformed is skipped. It could stop every region's names from loading.
- Both game pages skip a hex that the game state and the map geometry disagree about, instead of failing on every
  update.
- In the shared world's web page, hidden panels stay hidden: its own `display` rules showed them anyway.
- The arena's 404 page is styled: it linked only the shared tokens, which are variables, so it rendered as browser
  defaults on white.

### Changed

- The shared bar links to vramstoker, which was Iris (dh-shared 1.2.14).
- CI uses argus-ci v1.4.0 (suite rules, suite check, Pages deploy); `arena/scripts/vendor_agentify.py` hashes with `argus_cortex.hashing.sha256_file`.

## [0.3.0] - 2026-12-20

### Added

- Both sites serve a real `robots.txt` and `sitemap.xml` (#136).
- A release tag publishes the shared world's image, `ghcr.io/smk762/argus-realms`, and a GitHub Release with the
  version's section of this file (#122, #123). `make k8s-images APP_REF=<image>` runs a published image instead of
  building one.
- Property-based tests for the rules, the tick engine's orders and the solo game (#106), and for the arena in a browser
  (#170); CI on Python 3.13 (#110).

### Changed

- The tick worker verifies each drand round's BLS signature itself, with `py_ecc`, instead of trusting the relay (#116).
- On Kubernetes, tick workers reach the drand relays only through a beacon proxy that holds no database password (#119).
- Python dependencies install from `uv.lock` (#118, #121).
- The hosted Atlas is built from the published tile set, not from local bakes (#138).
- Requires argus-atlas 0.6 and argus-cortex 0.22. The shared world's `/health` answers 503 until every
  region's database is migrated and seeded, with `?checks=0` too, which used to answer 200 (#168).

### Fixed

- Realms answers an unknown path with a 404 page that search engines don't index, not with the game and a 200 (#120).
- Orders: buying off a mercenary no longer charges twice and leaves the hunt running when Start is set to a later time
  (#161), and an order that worked is no longer shown as refused (#163).
- Atlas: an area that fails to load no longer replaces the one chosen since (#79) or keeps the last area's place names
  on the map (#126), and the view still moves to it (#142).
- On a phone, tapping the arena's map still folds the panel after a change of region (#151).
- A looping tick worker outlives a database outage instead of exiting (#147).
- A drand relay can't hold up a tick with an endless reply (#94) or one that trickles in (#158).
- `make preview` needs only Cook Strait's tiles (#161), and doesn't export a bake over a downloaded set (#163) or a
  copied one once `make tiles-fetch` has recognised it (#164).

### Security

- The sea mask script refuses a tile download that redirects away from https (#86).

## [0.2.0] - 2026-12-10

### Added

- Arena: a chat that turns plain language into orders, on the player's own LLM key. Nothing loads, and nothing leaves
  the page, until the player opens it (#60).
- Arena: 16-bit character sprites that face the way they walk (#39), and a dialog for your character's colours (#40).
- Atlas: Australia, served from R2 by a tile Worker because it is too big for Cloudflare Pages (#76).
- The shared world runs on Kubernetes: Postgres through CloudNativePG, the API, and one tick worker per region (#48).
- Realms has Open Graph and Twitter card tags (#54).

### Changed

- Both sites deploy from CI, with the tiles from a GitHub release (#45). Production deploys only from a `v*` tag (#61).
- Cook Strait has all seven styles in the arena (#29), and Iceland is baked at chunk zoom 8 (#31).
- Requires argus-cortex 0.14 (#38).

### Fixed

- A paid order never charges more than the price the player confirmed (#63, #68).
- Exporting tiles again replaces the old ones instead of mixing with them (#41).

### Security

- Solo game ids can't be guessed, and off-origin scripts and stylesheets carry SRI hashes (#68).
- The scripts' downloads open only http(s) URLs (#72, #74).

## [0.1.0] - 2026-11-20

### Added

- The game's rules and tick engine, with the shared world's API and database schema.
- The solo arena in the browser: the Python rules in Pyodide, with no server (#3). The map is chosen at the start of a
  new game: Cook Strait or Iceland (#9).
- Atlas, the static map demo (#2), with the argus-atlas docs and how each map was made (#13, #14). Its maps and the
  arena's come from one set of bakes (#15).
- Bake plans for four more regions: Bonifacio, the Seto Inland Sea, the Salish Sea and the Cape (#8).
