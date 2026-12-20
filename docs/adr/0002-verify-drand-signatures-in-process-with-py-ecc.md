---
status: proposed
date: 2026-12-16
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [tick, beacon, security, dependencies]
---

# 0002. Verify each drand round's BLS signature in process, with py_ecc

## Context and problem

A battle seed is HMAC(daily secret, tick:battle:beacon), where the beacon is the first drand quicknet round published
after the tick has loaded its orders (`rules/beacon.py`). Until now a fetched round was kept when the relay's
`randomness` was sha256 of the `signature` it sent. The relay chooses both fields, so that check proves nothing: a
relay, or anyone between us and it, could hand the tick any 48 bytes and so choose the seed of every battle. Storing the
signature let a player check a round afterwards, but by then the tick had used it. (smk762/argus-realms#116.)

## Decision drivers

- A tick must be a pure function of DB state plus the tick seed (CLAUDE.md "Must never happen"). The seed's beacon must
  therefore be the real round before it is stored, not checked after the fact.
- quicknet signs with `bls-unchained-g1-rfc9380`: the signature is a G1 point over sha256 of the round, checked against
  the group's G2 public key (`rules/beacon.py` `SCHEME`, `PUBLIC_KEY`). Checking it needs BLS12-381 pairings and RFC 9380
  hash-to-G1, which the standard library doesn't have.
- The check runs once per tick on the world server, not in the browser arena (the arena has no beacon).

## Considered options

1. **py_ecc, in process.** Pure Python, MIT, from the Ethereum Foundation. Version 8 has hash-to-G1 and the Zcash point
   encoding drand uses. Measured on #116's branch at about 1 s per check (two pairings), once per tick. Chosen.
2. **Keep the hash check, rely on the stored signature.** Rejected: the relay picks both fields, so a forged round
   passes (`tests/test_beacon.py::test_fetch_rejects_a_signature_that_only_hashes_to_the_advertised_randomness`).
3. **A compiled BLS library (blst bindings or similar).** Not chosen for now. It would take milliseconds rather than a
   second, but it means a native dependency with wheels per platform, for a check that runs once a tick. Not benchmarked.

## Decision

- `rules.beacon.verified(b)` returns true only when `b.signature` is the quicknet group's signature of round `b.round`:
  a 48-byte compressed G1 point in the subgroup, checked by pairing against `PUBLIC_KEY` (decompressed and subgroup-checked once).
- `tick.beacon.fetch` keeps a round only when the round number matches, the randomness matches, and `verified` holds.
  Otherwise it tries the next relay, as before, and the tick skips if none verifies.
- `py_ecc>=8,<9` is a runtime dependency. It is imported inside the check, so `rules/` still loads without it in the
  Pyodide arena, which never calls it.
- INVARIANTS.md has a row for this ("A drand round kept when its signature is not the quicknet group's signature of
  that round"), enforced by `tests/test_beacon.py`.

## Consequences

- Good: a relay or a network attacker can no longer choose battle seeds. A round in `tick_beacons` was verified before
  any battle used it.
- Bad: about 1 s of CPU per tick, and four transitive packages (`eth-utils`, `eth-typing`, `eth-hash`, `cytoolz`/`toolz`)
  on the server install.
- Bad: if drand changes quicknet's scheme or key, every fetch fails and ticks skip until `SCHEME`/`PUBLIC_KEY` are
  updated. That's the safe direction, but it halts the world.

## When to revisit

When the check's time matters (shorter ticks, or verifying many rounds, e.g. a replay tool checking every stored round),
consider option 3. Also revisit if drand moves quicknet to another scheme, or py_ecc 9 changes the API.

## Sources

- smk762/argus-realms#116 (the fix and its tests); `src/atlas_realms/rules/beacon.py`, `src/atlas_realms/tick/beacon.py`
- CLAUDE.md "Must never happen" (replayable ticks, a tick without its drand beacon) and "Layout" (`beacon.py`)
- Timing: `rules.beacon.verified` on the test round in `tests/test_beacon.py`, three runs, 0.9–1.4 s each
