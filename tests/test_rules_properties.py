"""Property tests of the pure rules (`atlas_realms.rules`): dice, combat, movement, splits and chunks.

The example tests next to each module pin the documented cases; these let hypothesis choose the inputs and check what
must hold for every one of them. Each oracle here is written from the module's docstring, not from its code: a short
second implementation of the dice stream and of a battle (what a third party verifying a log would write), a plain
Dijkstra for the pathfinder, a recursive definition of a ready tile. A failing input is pinned as an `@example` with
its fix. The profiles are in conftest.py; `HYPOTHESIS_PROFILE=deep` hunts.
"""

import hashlib
import heapq
import hmac
import math
from fractions import Fraction

import h3
import pytest
from argus_atlas.mercator import lonlat_to_mercator, tile_bounds, tiles_covering
from hypothesis import assume, example, given
from hypothesis import strategies as st

from atlas_realms.rules.chunks import at_zoom, cell_chunks, home_chunk
from atlas_realms.rules.combat import Modifier, Outcome, Side, resolve_battle
from atlas_realms.rules.dice import Dice, battle_seed
from atlas_realms.rules.movement import advance, find_path
from atlas_realms.rules.split import after_split, split_holdings
from atlas_realms.rules.tunables import DEFAULT, Tunables

CENTRE = h3.latlng_to_cell(-41.2865, 174.7762, 5)  # Wellington

# -- dice ----------------------------------------------------------------------------------------------------------

WORD_SPAN = 2**32  # the documented stream is read in 4-byte words

seeds = st.binary(max_size=40)
any_int = st.integers(-(2**70), 2**70)
# Ranges a word can fill: mostly small, with the widest (a whole word) and the ones that reject about half the words.
widths = st.one_of(
    st.integers(1, 200), st.integers(1, WORD_SPAN), st.sampled_from([2**31 + 1, WORD_SPAN - 1, WORD_SPAN])
)
ranges = st.builds(lambda lo, n: (lo, lo + n - 1), st.integers(-(2**40), 2**40), widths)


class LogReader:
    """The dice as someone verifying a battle log would write them from `rules/dice.py`'s docstring alone."""

    def __init__(self, seed: bytes) -> None:
        self.words = self._words(seed)

    @staticmethod
    def _words(seed: bytes):
        block = 0
        while True:
            digest = hashlib.sha256(seed + block.to_bytes(8, "big")).digest()
            for i in range(0, len(digest), 4):
                yield int.from_bytes(digest[i : i + 4], "big")
            block += 1

    def randint(self, lo: int, hi: int) -> int:
        n = hi - lo + 1
        usable = WORD_SPAN - WORD_SPAN % n  # words at or past this would favour the low values: skip them
        while (w := next(self.words)) >= usable:
            pass
        return lo + w % n


@given(seed=seeds, lo=any_int, hi=any_int)
@example(seed=b"", lo=0, hi=2**32)  # one value more than a word holds: once an endless wait for a word that fits
@example(seed=b"", lo=0, hi=2**32 - 1)  # exactly a word: every word fits
@example(seed=b"", lo=5, hi=4)
def test_randint_stays_in_its_range_and_refuses_only_a_range_it_cannot_fill(seed, lo, hi):
    n = hi - lo + 1
    if 1 <= n <= WORD_SPAN:
        assert lo <= Dice(seed).randint(lo, hi) <= hi
    else:  # empty, or more values than one 4-byte word can choose between
        with pytest.raises(ValueError):
            Dice(seed).randint(lo, hi)


@given(seed=seeds, draws=st.lists(ranges, max_size=40))
def test_the_same_seed_gives_the_same_stream(seed, draws):
    a, b = Dice(seed), Dice(seed)
    assert [a.randint(lo, hi) for lo, hi in draws] == [b.randint(lo, hi) for lo, hi in draws]


@given(seed=seeds, draws=st.lists(ranges, max_size=60))
def test_the_stream_matches_an_independent_reading_of_the_documented_method(seed, draws):
    dice, reader = Dice(seed), LogReader(seed)
    assert [dice.randint(lo, hi) for lo, hi in draws] == [reader.randint(lo, hi) for lo, hi in draws]


@given(seed=seeds, n=st.integers(0, 80))
def test_d100_is_one_to_a_hundred_from_the_same_stream(seed, n):
    dice, reader = Dice(seed), LogReader(seed)
    rolls = [dice.d100() for _ in range(n)]
    assert all(1 <= r <= 100 for r in rolls)
    assert rolls == [reader.randint(1, 100) for _ in range(n)]


@given(
    secret=st.binary(max_size=64),
    tick=st.integers(0, 2**40),
    battle=st.integers(0, 2**20),
    beacon=st.none() | st.binary(max_size=48),
)
def test_the_battle_seed_is_the_documented_hmac(secret, tick, battle, beacon):
    message = f"{tick}:{battle}" if beacon is None else f"{tick}:{battle}:{beacon.hex()}"
    assert battle_seed(secret, tick, battle, beacon) == hmac.new(secret, message.encode(), hashlib.sha256).digest()


battle_keys = st.tuples(st.integers(0, 5000), st.integers(0, 50), st.none() | st.binary(max_size=4))


@given(
    secret=st.binary(max_size=16), a=battle_keys, b=battle_keys, same=st.sets(st.sampled_from([0, 1, 2]), max_size=2)
)
def test_two_battles_never_share_a_seed(secret, a, b, same):
    """Tick, battle number and beacon each change the seed, alone or together: no two battles roll the same dice."""
    b = tuple(a[i] if i in same else b[i] for i in range(3))  # often they differ in one of the three only
    assume(a != b)
    assert battle_seed(secret, *a) != battle_seed(secret, *b)


# -- combat --------------------------------------------------------------------------------------------------------

# The engine only ever starts a battle between sides with HP left (a fallen unit is off the map, a beaten garrison is
# walked over), so a side starts at 1 or more.
modifiers = st.lists(
    st.builds(Modifier, source=st.sampled_from(["attack_bonus", "defence_bonus", "veteran", "class:tank"]),
              value=st.one_of(st.sampled_from([0.0, 0.05, 0.15, 0.2, 0.25, 0.3, -0.25]), st.floats(-3, 3))),
    max_size=4,
)  # fmt: skip
modifiers = st.just([]) | modifiers  # with none on either side a roll is often a tie
sides = st.builds(Side, unit_id=st.sampled_from(["1", "2", "garrison:x"]), hp=st.integers(1, 700), modifiers=modifiers)
battle_tunables = st.builds(
    lambda rolls, lo, extra: DEFAULT.model_copy(
        update={"battle_rolls": rolls, "damage_min": lo, "damage_max": lo + extra}
    ),
    st.integers(0, 14),
    st.integers(0, 60),
    st.integers(0, 40),
)


def verify_log(attacker: Side, defender: Side, seed: bytes, t: Tunables) -> dict:
    """A battle re-run from its log by the docstring of `rules/combat.py`, on the log reader's own dice."""
    dice = LogReader(seed)
    a_hp, d_hp = attacker.hp, defender.hp
    a_mult = 1 + sum(m.value for m in attacker.modifiers)
    d_mult = 1 + sum(m.value for m in defender.modifiers)
    rolls = []
    for _ in range(t.battle_rolls):
        a, d = dice.randint(1, 100), dice.randint(1, 100)
        if a * a_mult == d * d_mult:
            rolls.append((a, d, None, 0))
        else:
            damage = dice.randint(t.damage_min, t.damage_max)
            if a * a_mult > d * d_mult:
                d_hp = max(0, d_hp - damage)
                rolls.append((a, d, "attacker", damage))
            else:
                a_hp = max(0, a_hp - damage)
                rolls.append((a, d, "defender", damage))
        if 0 in (a_hp, d_hp):
            break
    outcome = "attacker_won" if d_hp == 0 else "defender_won" if a_hp == 0 else "both_wounded"
    return {"rolls": rolls, "attacker_hp": a_hp, "defender_hp": d_hp, "outcome": outcome}


@given(attacker=sides, defender=sides, seed=seeds, t=battle_tunables)
def test_a_battle_only_wounds_and_stops_at_the_first_fall(attacker, defender, seed, t):
    r = resolve_battle(attacker, defender, Dice(seed), t)
    assert 0 <= r.attacker_hp_after <= attacker.hp
    assert 0 <= r.defender_hp_after <= defender.hp
    assert len(r.rolls) <= t.battle_rolls

    a_hp, d_hp = attacker.hp, defender.hp
    for i, roll in enumerate(r.rolls):
        assert a_hp > 0 and d_hp > 0, f"roll {i} was thrown after a side had fallen"
        assert 1 <= roll.attacker_d100 <= 100 and 1 <= roll.defender_d100 <= 100
        assert roll.attacker_strength == roll.attacker_d100 * attacker.multiplier
        assert roll.defender_strength == roll.defender_d100 * defender.multiplier
        if roll.attacker_strength == roll.defender_strength:
            assert roll.winner is None and roll.damage == 0
        else:
            assert roll.winner == ("attacker" if roll.attacker_strength > roll.defender_strength else "defender")
            assert t.damage_min <= roll.damage <= t.damage_max
        if roll.winner == "attacker":
            d_hp = max(0, d_hp - roll.damage)
        elif roll.winner == "defender":
            a_hp = max(0, a_hp - roll.damage)
    assert (a_hp, d_hp) == (r.attacker_hp_after, r.defender_hp_after)  # the log's rolls add up to its result
    if len(r.rolls) < t.battle_rolls:
        assert 0 in (a_hp, d_hp)  # only a fall ends a battle early

    assert not (a_hp == 0 and d_hp == 0)  # a roll wounds one side
    expected = Outcome.ATTACKER_WON if d_hp == 0 else Outcome.DEFENDER_WON if a_hp == 0 else Outcome.BOTH_WOUNDED
    assert r.outcome is expected


@given(attacker=sides, defender=sides, seed=seeds, t=battle_tunables)
def test_a_battle_replays_exactly_from_its_own_result(attacker, defender, seed, t):
    r = resolve_battle(attacker, defender, Dice(seed), t)
    assert r.seed == seed.hex()
    again = resolve_battle(r.attacker, r.defender, Dice(bytes.fromhex(r.seed)), t)
    assert again == r
    # And from its JSON, the form the public log stores.
    logged = type(r).model_validate_json(r.model_dump_json())
    assert resolve_battle(logged.attacker, logged.defender, Dice(bytes.fromhex(logged.seed)), t) == logged


@given(attacker=sides, defender=sides, seed=seeds, t=battle_tunables)
def test_a_third_party_can_verify_a_battle_from_its_log(attacker, defender, seed, t):
    r = resolve_battle(attacker, defender, Dice(seed), t)
    assert {
        "rolls": [(x.attacker_d100, x.defender_d100, x.winner, x.damage) for x in r.rolls],
        "attacker_hp": r.attacker_hp_after,
        "defender_hp": r.defender_hp_after,
        "outcome": r.outcome.value,
    } == verify_log(attacker, defender, seed, t)


# -- movement ------------------------------------------------------------------------------------------------------

MAP = sorted(h3.grid_disk(CENTRE, 3))
BEYOND = sorted(h3.grid_ring(CENTRE, 4))  # off the map: no cost, so never entered
# Costs are halves and quarters, which floats add exactly: a route's cost is the same in whatever order it is summed.
STEP_COSTS = [None, None, 0.5, 1.0, 1.0, 2.0, 4.0]
maps = st.lists(st.sampled_from(STEP_COSTS), min_size=len(MAP), max_size=len(MAP)).map(
    lambda costs: dict(zip(MAP, costs, strict=True))
)


def dijkstra(start: str, costs: dict[str, float | None]) -> dict[str, float]:
    """The cheapest cost to enter each reachable cell from `start`, by the textbook method."""
    dist = {start: 0.0}
    queue = [(0.0, start)]
    while queue:
        d, cell = heapq.heappop(queue)
        if d > dist[cell]:
            continue
        for nxt in h3.grid_disk(cell, 1):
            c = costs.get(nxt)
            if nxt != cell and c is not None and d + c < dist.get(nxt, math.inf):
                dist[nxt] = d + c
                heapq.heappush(queue, (d + c, nxt))
    return dist


@given(
    costs=maps,
    start=st.sampled_from(MAP),
    goal=st.sampled_from(MAP + BEYOND[:6]),
    floor=st.sampled_from([0.0, 0.25, 0.5]),  # never above the cheapest cost, as find_path asks
    budget=st.sampled_from([50_000, 50_000, 50_000, 1, 6]),
)
def test_a_path_is_a_cheapest_walk_over_passable_neighbours(costs, start, goal, floor, budget):
    path = find_path(start, goal, costs.get, floor=floor, max_expansions=budget)
    best = dijkstra(start, costs)
    if start == goal:
        assert path == []
        return
    if path is None:
        if budget == 50_000:  # a search cut short may give up; a full one says None only when there is no way
            assert goal not in best
        return
    assert goal in best and path[-1] == goal
    assert len(set(path)) == len(path) and start not in path
    for a, b in zip([start, *path], path, strict=False):
        assert h3.are_neighbor_cells(a, b)
        assert costs.get(b) is not None
    assert sum(costs[c] for c in path) == best[goal]


quarters = st.integers(0, 40).map(lambda n: n / 4)


@given(
    costs=maps,
    path=st.lists(st.sampled_from(MAP), max_size=8),
    progress=quarters,
    minutes=quarters,
    march=st.booleans(),
    enemies=st.frozensets(st.sampled_from(MAP), max_size=6),
)
def test_a_tick_of_marching_spends_no_more_than_it_earned(costs, path, progress, minutes, march, enemies):
    r = advance(path, progress, costs.get, enemies.__contains__, minutes=minutes, march=march)
    earned = progress + minutes * (2 if march else 1)
    assert r.steps + r.path == path  # the cells entered, then the route left, in order
    assert all(costs[c] is not None and c not in enemies for c in r.steps)  # never into a wall or through an enemy
    spent = sum(costs[c] for c in r.steps)
    assert spent <= earned
    if r.blocked:
        assert r.contact is None and costs[r.path[0]] is None and r.progress == 0
    elif r.contact is not None:
        # Contact is the next cell, the unit could pay for the step, and it stays outside with nothing banked.
        assert r.contact == r.path[0] and r.contact in enemies
        assert costs[r.contact] <= earned - spent and r.progress == 0
    elif r.path:
        assert r.progress == earned - spent
        assert r.progress < costs[r.path[0]]  # it stopped only because the next cell costs more than is left
    else:
        assert r.progress == 0  # arrived: nothing carries over


# -- splits --------------------------------------------------------------------------------------------------------

REALM = sorted(h3.grid_disk(CENTRE, 2))  # res 5
CHILDREN = sorted(c for p in REALM for c in h3.cell_to_children(p, 6))
split_tunables = st.builds(
    lambda cap, with_capital, growth: DEFAULT.model_copy(
        update={"hex_cap": cap, "hex_cap_with_capital": with_capital, "split_cap_growth": growth}
    ),
    st.integers(1, 8),
    st.integers(1, 20),
    st.sampled_from([1.0, 1.1, 1.25, 1.5, 2.0]),
)


def component(seed: str, pool: set[str]) -> set[str]:
    seen, todo = {seed}, [seed]
    while todo:
        for n in h3.grid_disk(todo.pop(), 1):
            if n in pool and n not in seen:
                seen.add(n)
                todo.append(n)
    return seen


@given(
    held=st.lists(st.sampled_from(REALM), max_size=9, unique=True),
    capital=st.none() | st.sampled_from(REALM),
    unit_hex=st.none() | st.sampled_from(REALM) | st.sampled_from(CHILDREN),
    sea=st.frozensets(st.sampled_from(CHILDREN), max_size=len(CHILDREN)),
    t=split_tunables,
    order=st.randoms(use_true_random=False),
)
def test_a_split_keeps_connected_land_children_within_the_new_cap(held, capital, unit_hex, sea, t, order):
    r = split_holdings(held, capital, unit_hex, lambda c: c not in sea, 6, t)
    new = after_split(t, 6)
    pool = {c for c in CHILDREN if h3.cell_to_parent(c, 5) in held and c not in sea}

    assert set(r.kept) <= pool  # land children of held cells, nothing else
    assert len(set(r.kept)) == len(r.kept)
    assert bool(r.kept) == bool(pool)
    if r.capital is not None:
        assert capital in held and h3.cell_to_parent(r.capital, 5) == capital
        assert r.kept[0] == r.capital
        centre = h3.cell_to_center_child(capital, 6)
        assert r.capital == centre or centre in sea  # it only moves off the centre when the centre is sea
        cap = new.hex_cap_with_capital
    else:
        # The capital is lost only when the player didn't hold it or none of its children is land.
        assert capital not in held or not any(h3.cell_to_parent(c, 5) == capital for c in pool)
        cap = new.hex_cap
    assert len(r.kept) <= cap
    if r.kept:
        reach = component(r.kept[0], pool)
        assert set(r.kept) <= component(r.kept[0], set(r.kept))  # connected through the kept cells themselves
        assert len(r.kept) == min(cap, len(reach))  # and nothing reachable is given up while the cap has room

    shuffled = list(held)
    order.shuffle(shuffled)
    assert split_holdings(shuffled, capital, unit_hex, lambda c: c not in sea, 6, t) == r  # not the order held came in


@given(
    cap=st.integers(1, 5000),
    with_capital=st.integers(1, 5000),
    growth=st.sampled_from(["1", "1.1", "1.25", "1.5", "1.75", "2", "2.5", "3"]),
    res=st.integers(6, 9),
)
def test_a_split_grows_each_cap_by_the_growth_rounded_up(cap, with_capital, growth, res):
    t = DEFAULT.model_copy(
        update={"hex_cap": cap, "hex_cap_with_capital": with_capital, "split_cap_growth": float(growth)}
    )
    new = after_split(t, res)
    assert new.hex_cap == math.ceil(cap * Fraction(growth))  # exact arithmetic: 50 x 1.1 is 55, not 56
    assert new.hex_cap_with_capital == math.ceil(with_capital * Fraction(growth))
    assert new.h3_resolution == res
    changed = {"h3_resolution", "hex_cap", "hex_cap_with_capital"}
    assert new.model_dump(exclude=changed) == t.model_dump(exclude=changed)


# -- chunks --------------------------------------------------------------------------------------------------------


@st.composite
def baked(draw, z: int):
    """Ready chunks around the game's zoom `z`: coarser and finer tiles, the finer ones in whole or broken quads."""
    out: set[tuple[int, int, int]] = set()
    for _ in range(draw(st.integers(0, 5))):
        tz = draw(st.integers(max(0, z - 2), z + 1))
        side = min(2**tz, 3)
        tiles = [(tz, draw(st.integers(0, side - 1)), draw(st.integers(0, side - 1)))]
        for _ in range(draw(st.integers(0, 3))):  # replace each by its four children, perhaps with some missing
            tiles = [(k + 1, 2 * x + i, 2 * y + j) for k, x, y in tiles for i in (0, 1) for j in (0, 1)]
            missing = draw(st.lists(st.sampled_from(tiles), max_size=2, unique=True))
            tiles = [t for t in tiles if t not in missing]
            if not tiles:
                break
        out.update(tiles)
    return out


def ready_by_definition(tiles: set[tuple[int, int, int]], z: int) -> set[tuple[int, int, int]]:
    """`at_zoom` as its docstring defines it: a z-tile is ready inside any coarser ready tile, or once ready tiles
    finer than it cover all of it."""
    deepest = max((t[0] for t in tiles), default=z)

    def covered(tz: int, x: int, y: int) -> bool:
        if (tz, x, y) in tiles:
            return True
        return tz < deepest and all(covered(tz + 1, 2 * x + i, 2 * y + j) for i in (0, 1) for j in (0, 1))

    out = set()
    for tz, x, y in tiles:
        if tz <= z:
            k = 2 ** (z - tz)
            out |= {(z, x * k + i, y * k + j) for i in range(k) for j in range(k)}
        else:
            k = 2 ** (tz - z)
            if covered(z, x // k, y // k):
                out.add((z, x // k, y // k))
    return out


@given(st.data())
def test_ready_tiles_at_the_game_zoom_match_the_definition_and_only_grow_with_more_tiles(data):
    z = data.draw(st.integers(0, 4), label="z")
    some, more = data.draw(baked(z), label="some"), data.draw(baked(z), label="more")
    ready = at_zoom(some, z)
    assert ready == ready_by_definition(some, z)
    assert all(t[0] == z for t in ready)
    assert at_zoom([list(t) for t in sorted(some)], z) == ready  # a manifest lists them as JSON arrays
    assert ready <= at_zoom(some | more, z)  # another ready tile never makes one unready
    assert at_zoom(ready, z) == ready


def _mercator_ring(cell: str) -> list[tuple[float, float]]:
    return [lonlat_to_mercator(lng, lat) for lat, lng in h3.cell_to_boundary(cell)]


@given(
    lat=st.floats(-70, 70),
    lng=st.floats(-179.9, 179.9),
    res=st.integers(4, 7),
    z=st.integers(6, 12),
    inside=st.lists(st.tuples(st.integers(0, 5), st.floats(0, 1), st.floats(0, 1)), min_size=1, max_size=12),
)
# A hex wider than a chunk (Iceland's, at the game's sizes): once taken for one that wraps the antimeridian, so a
# chunk that only an edge crosses was left out.
@example(lat=64.54564844165925, lng=-19.011756796139093, res=5, z=10, inside=[(3, 0.03125, 0.953125)])
@example(lat=0.0, lng=5.0, res=4, z=11, inside=[(3, 0.0, 1.0)])
@example(lat=-16.5, lng=179.99, res=5, z=10, inside=[(0, 0.5, 0.25)])  # a hex that does wrap
def test_a_hex_needs_every_chunk_its_outline_touches(lat, lng, res, z, inside):
    cell = h3.latlng_to_cell(lat, lng, res)
    chunks = cell_chunks(cell, z)
    assert chunks == sorted(set(chunks)) and all(t[0] == z for t in chunks)
    assert all(0 <= x < 2**z and 0 <= y < 2**z for _, x, y in chunks)
    assert home_chunk(cell, z) in chunks
    ring = _mercator_ring(cell)
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    assume(max(xs) - min(xs) < 1e7)  # a hex across the antimeridian has no box on the map: only its corners count
    for _, x, y in chunks:  # no chunk the hex doesn't reach
        x0, y0, x1, y1 = tile_bounds(z, x, y)
        assert x0 <= max(xs) and min(xs) <= x1 and y0 <= max(ys) and min(ys) <= y1
    # Any point inside the outline lies in one of the chunks.
    cx, cy = sum(xs) / len(ring), sum(ys) / len(ring)
    for i, u, v in inside:
        a, b = ring[i % len(ring)], ring[(i + 1) % len(ring)]
        if u + v > 1:
            u, v = 1 - u, 1 - v
        u, v = 0.9 * u, 0.9 * v  # stay off the outline itself, where a tile may be touched by a point only
        px, py = cx + u * (a[0] - cx) + v * (b[0] - cx), cy + u * (a[1] - cy) + v * (b[1] - cy)
        tx, ty, _, _ = tiles_covering((px, py, px, py), z)
        assert (z, tx, ty) in chunks
