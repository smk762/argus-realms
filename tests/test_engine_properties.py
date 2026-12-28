"""Property tests of the tick engine's orders step (`_Tick.apply_orders`, `run_tick`).

Orders arrive as JSON from a browser, so the engine sees any order kind with any payload. Hypothesis builds a small
world in any state the engine itself can leave behind (owners, garrisons, shields, contracts, units on and off the
map) and a batch of orders whose payloads are any JSON at all, and checks what a tick must keep whatever it is
given: it never raises, answers every order, mints or loses no coin outside the ledger, and leaves the world in a
state the next tick can run on. `check_tick` is shared with the solo session model (tests/test_solo_model.py).
"""

import copy
import math
from fractions import Fraction

import h3
import pytest
from hypothesis import assume, example, given
from hypothesis import strategies as st

from atlas_realms.rules.classes import CLASSES
from atlas_realms.rules.combat import Outcome
from atlas_realms.rules.tunables import DEFAULT, Tunables
from atlas_realms.tick.engine import MODES, SERVICES, TickOutput, garrison_max, over_price, run_tick
from atlas_realms.tick.world import Contract, Hex, Order, Unit, User, World

CENTRE = h3.latlng_to_cell(-41.2865, 174.7762, DEFAULT.h3_resolution)
CELLS = sorted(h3.grid_disk(CENTRE, 2))
OFF_MAP = sorted(h3.grid_ring(CENTRE, 3))[:3]
KINDS = [
    "move", "cancel", "mode", "respawn", "class", "repair", "shield", "shield_schedule", "hire", "cancel_contract",
    "buy_city", "rename", "nemesis", "hunt", "pursue",
]  # fmt: skip
KEYS = ["to", "class", "hex", "hp", "max_price", "on", "from", "bot", "kind", "target", "offer", "start", "id",
        "name", "user", "clan", "mode"]  # fmt: skip
# The contract statuses in the order they may be passed through; nothing goes back.
NEXT_STATUS = {
    "queued": {"queued", "active", "cancelled"},
    "active": {"active", "done", "broken"},
    "done": {"done"},
    "broken": {"broken"},
    "cancelled": {"cancelled"},
}

# Tunables that make the rarer steps happen within a tick or two: fees, a treasury cap, a fast walk.
TUNABLES = [
    DEFAULT,
    DEFAULT.model_copy(update={"walk_kmh": 1500.0, "l_walk": 30, "l_march": 200}),
    DEFAULT.model_copy(update={"walk_kmh": 1500.0, "treasury_cap": 30_000, "fee_repair": None, "hex_cap": 1}),
    DEFAULT.model_copy(update={"walk_kmh": 1500.0, "hex_cap": 6, "respawn_timeout": 1, "bot_speed": 1.0}),
]

# -- any JSON ------------------------------------------------------------------------------------------------------

json_scalars = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(-5, 12),
    st.integers(),
    st.sampled_from([10**400, -(10**400), 2**63, 2**31]),  # JSON has no integer limit
    st.floats(),  # NaN and the infinities: Python's json reads them
    st.sampled_from([1e308, -1e308, 0.1, 12.4]),
    st.text(max_size=12),
    st.sampled_from(["9" * 400, "1e999", "nan", " 7 ", "\x00", "a\tb\n c"]),
)
json_values = st.recursive(
    json_scalars, lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=4), inner, max_size=3)
)
# What a real client would send for some key: a hex, a player, a class, a service, a price.
plausible = st.one_of(
    st.sampled_from(CELLS + OFF_MAP),
    st.integers(0, 7),
    st.sampled_from(sorted(CLASSES) + list(SERVICES) + list(MODES)),
    st.integers(0, 2000),
    st.floats(0, 100, allow_nan=False),
)
payloads = st.dictionaries(st.sampled_from(KEYS) | st.text(max_size=5), plausible | json_values, max_size=6)


def _sensible_parts(world: World):
    """Choices `sensible_orders` can draw, and the marches, users, bots and cities each branch needs.

    A march is an on-map unit's owner moving onto a hex another unit occupies and that player's own units do not —
    not every user's order, and not a hex held by themselves or by no one.
    """
    users = sorted(world.users)
    bots = [u for u in users if world.users[u].bot]
    for_sale = sorted(c for c, h in world.hexes.items() if h.owner_id in bots)
    standing = [u for u in world.units.values() if u.on_map]
    own_hexes: dict[int, set[str]] = {}
    for u in standing:
        if u.user_id in world.users:
            own_hexes.setdefault(u.user_id, set()).add(u.hex)
    marches = []
    for owner, hexes in sorted(own_hexes.items()):
        targets = tuple(sorted({u.hex for u in standing if u.user_id != owner and u.hex not in hexes}))
        if targets:
            marches.append((owner, targets))
    choices = []
    if marches:
        choices.append("move")
    if bots:
        choices.append("hire")
    if for_sale:
        choices.append("buy_city")
    if world.contracts:
        choices.append("cancel_contract")
    return choices, marches, users, bots, for_sale


@st.composite
def sensible_orders(draw, world: World) -> tuple[int, str, dict]:
    """(player, kind, payload) for an order this world could well accept: a purchase of a city a bot holds, a
    contract's own hirer cancelling it, a hire at the asking price, a march on another unit."""
    choices, marches, users, bots, for_sale = _sensible_parts(world)
    assume(choices)  # this world has nothing of the kinds above
    kind = draw(st.sampled_from(choices))
    if kind == "buy_city":
        rich = max(users, key=lambda u: world.users[u].treasury)  # whoever can pay, cap or no cap
        return draw(st.sampled_from([rich, *users])), kind, {"hex": draw(st.sampled_from(for_sale))}
    if kind == "cancel_contract":
        c = world.contracts[draw(st.sampled_from(sorted(world.contracts)))]
        return c.hirer, kind, {"id": c.id}
    if kind == "hire":
        payload = {"bot": draw(st.sampled_from(bots)), "kind": draw(st.sampled_from(SERVICES))}
        return draw(st.sampled_from(users)), kind, {**payload, "target": draw(st.sampled_from(users))}
    owner, targets = draw(st.sampled_from(marches))
    return owner, kind, {"to": draw(st.sampled_from(targets))}


@st.composite
def order_batches(draw, world: World, max_size: int = 8) -> list[Order]:
    n = draw(st.integers(0, max_size))
    ids = draw(st.lists(st.integers(1, 10_000), min_size=n, max_size=n, unique=True))
    anything = st.tuples(
        st.sampled_from([*sorted(world.users), 99]),  # 99: nobody
        st.sampled_from(KINDS) | st.text(max_size=8),
        payloads,
    )
    # Skip the sensible branch when this world has none: drawing it would reject the whole example.
    pool = anything | sensible_orders(world) if _sensible_parts(world)[0] else anything
    orders = []
    for oid in ids:
        user, kind, payload = draw(pool)
        orders.append(Order(id=oid, user_id=user, kind=kind, payload=payload, seq=draw(st.integers(1, 6))))
    return orders  # ties in seq fall back to the id


# -- any world -----------------------------------------------------------------------------------------------------


@st.composite
def worlds(draw) -> World:
    tick = draw(st.sampled_from([0, 1, 7, 1438, 1439, 1440, 2879, 5000]))  # a game day is 1440 ticks
    uids = list(range(1, draw(st.integers(1, 5)) + 1))
    users = {
        uid: User(
            id=uid,
            treasury=draw(st.sampled_from([0, 49, 2_500, 30_000, 400_000])),
            clan_id=draw(st.sampled_from([None, None, 1, 2])),
            subscriber=draw(st.booleans()),
            bot=draw(st.booleans()),
            nemesis_user=draw(st.sampled_from([None, None, *uids])),
            nemesis_clan=draw(st.sampled_from([None, None, 1, 2])),
            nemesis_tick=draw(st.sampled_from([None, 0, tick])),
        )
        for uid in uids
    }

    hexes = {}
    for cell in CELLS:
        zone = draw(st.sampled_from(["land"] * 6 + ["spawn", "water", "corridor", "fog"]))
        h = Hex(
            h3=cell,
            zone=zone,
            tier=draw(st.sampled_from([None, 1, 3, 5])),
            playable=draw(st.sampled_from([True] * 5 + [False])),
            chunks=draw(st.sampled_from([(), ((10, 1009, 640),), ((10, 1009, 640), (10, 1010, 640))])),
        )
        if zone == "land" and draw(st.booleans()):
            h.owner_id = draw(st.sampled_from(uids))
            h.owner_since_tick = draw(st.sampled_from([0, tick]))
            h.is_user_capital = draw(st.sampled_from([False, False, True]))
            h.garrison_hp = draw(st.sampled_from([None, 0, 1, 50, garrison_max(h)]))
            h.name = draw(st.sampled_from([None, "Port Nowhere"]))
            if draw(st.booleans()):
                h.flip_user_id, h.flip_progress = draw(st.sampled_from(uids)), draw(st.integers(0, 70))
        hexes[cell] = h

    units = {}
    for uid in uids:
        if draw(st.integers(0, 9)) == 0:
            continue  # a player with no unit
        on_map = draw(st.sampled_from([True, True, True, False]))
        shield = draw(st.sampled_from([0, 0, 0, 37, DEFAULT.shield_hp_mult * DEFAULT.max_hp])) if on_map else 0
        # A schedule is two minutes of the game day, or none.
        schedule = draw(st.sampled_from([(None, None), ((tick + 1) % 1440, 9), (3, (tick + 1) % 1440)]))
        units[uid] = Unit(
            id=uid,
            user_id=uid,
            hex=draw(st.sampled_from(CELLS)),
            hp=draw(st.integers(1, 100)) if on_map else 0,
            path=draw(st.lists(st.sampled_from(CELLS), max_size=3)) if on_map else [],
            progress=draw(st.sampled_from([0.0, 0.5, 3.0, 40.0])) if on_map else 0.0,
            mode=draw(st.sampled_from(MODES)) if on_map else "none",
            attack_bonus=draw(st.sampled_from([0.0, 0.15])),
            defence_bonus=draw(st.sampled_from([0.05, 0.2])),
            arrival_tick=draw(st.sampled_from([None, tick])),
            respawn_deadline=None if on_map else tick + draw(st.integers(0, 3)),
            order_seq=draw(st.sampled_from([None, 1, 2])),
            unit_class=draw(
                st.sampled_from([*sorted(CLASSES), "retired-class"])
            ),  # an unknown class plays as the default
            class_changed_tick=draw(st.sampled_from([None, 0, tick])),
            battles_since_class=draw(st.integers(0, 2)),
            kills=draw(st.integers(0, 12)),
            veteran=users[uid].bot,
            shield_hp=shield,
            shield_ready=draw(st.sampled_from([None, tick, tick + 30])),
            shield_used=draw(st.sampled_from([0, 5, 719, 720])),
            shield_day=draw(st.sampled_from([None, tick // 1440])),
            shield_from=schedule[0],
            shield_to=schedule[1],
            pursue=draw(st.sampled_from([None, None, *uids])) if on_map and not shield else None,
            hunting=draw(st.booleans()) if on_map and not shield else False,
            hunt_used=draw(st.sampled_from([0, 59, 60])),
            hunt_day=draw(st.sampled_from([None, tick // 1440])),
        )
    # Some units stand ready to step onto another: where it is an enemy's, that is a battle this tick.
    for u in units.values():
        others = sorted(o.hex for o in units.values() if o.id != u.id and o.on_map and o.hex != u.hex)
        if u.on_map and others and draw(st.integers(0, 2)) == 0:
            u.path, u.progress = [draw(st.sampled_from(others))], 40.0

    contracts = {}
    bots = [uid for uid in uids if users[uid].bot]
    busy: set[int] = set()  # a bot works one mercenary or guard job at a time
    for cid in range(1, draw(st.integers(0, 4)) + 1 if bots and len(uids) > 1 else 1):
        bot = draw(st.sampled_from(bots))
        kind = draw(st.sampled_from(SERVICES))
        status = draw(st.sampled_from(["queued", "active", "done", "broken", "cancelled"]))
        if status == "active" and kind != "protect":
            if bot in busy:
                status = "queued"
            busy.add(bot)
        contracts[cid] = Contract(
            id=cid,
            bot=bot,
            hirer=draw(st.sampled_from([u for u in uids if u != bot])),
            kind=kind,
            price=draw(st.sampled_from([0, 7_500, 20_000])),
            start=draw(st.sampled_from([0, tick, tick + 1, tick + 50])),
            minutes=draw(st.sampled_from([0, 1, 15, 60])),
            target_user=draw(st.sampled_from([None, *uids])) if kind == "merc" else None,
            target_clan=draw(st.sampled_from([None, 1, 2])) if kind == "merc" else None,
            status=status,
            began=None if status in ("queued", "cancelled") else draw(st.sampled_from([0, tick])),
        )
    ready = draw(st.sampled_from([set(), {(10, 1009, 640)}, {(10, 1009, 640), (10, 1010, 640)}]))
    return World(tick=tick, hexes=hexes, units=units, users=users, ready_chunks=ready, contracts=contracts)


# -- what a tick must keep -----------------------------------------------------------------------------------------


def is_id(x) -> bool:
    return type(x) is int  # not a bool: True would pass for player 1 in a lookup, but it is not a row's id


def check_tick(before: World, out: TickOutput, t: Tunables, orders: list[Order] = ()) -> None:
    """Everything a tick must leave true, given the world it started from."""
    w = out.world
    assert w.tick == before.tick + 1

    # Every order is answered, in words.
    assert set(out.order_results) == {o.id for o in orders}
    assert all(isinstance(r, str) and r for r in out.order_results.values())

    # Coins: none below zero, and every change is in the ledger.
    assert set(w.users) == set(before.users)
    booked = dict.fromkeys(w.users, 0)
    for e in out.ledger:
        assert is_id(e.user_id) and e.user_id in w.users and type(e.amount) is int and e.reason
        booked[e.user_id] += e.amount
    for uid, user in w.users.items():
        assert type(user.treasury) is int and user.treasury >= 0, f"player {uid} holds {user.treasury}"
        assert user.treasury - before.users[uid].treasury == booked[uid], f"player {uid}'s coins moved off the ledger"
        assert user.nemesis_user is None or is_id(user.nemesis_user)
        assert user.nemesis_clan is None or is_id(user.nemesis_clan)

    # Units: on the map with HP, or off it with none.
    assert set(w.units) == set(before.units)
    for u in w.units.values():
        assert u.hex in w.hexes and all(c in w.hexes for c in u.path)
        assert 0 <= u.hp <= t.max_hp and (u.hp > 0) == u.on_map
        assert 0 <= u.shield_hp <= t.shield_hp_mult * t.max_hp and (u.on_map or not u.shield_hp)
        assert math.isfinite(u.progress) and u.progress >= 0
        assert u.mode in MODES
        assert u.pursue is None or (is_id(u.pursue) and u.pursue in w.users)
        assert u.shield_from is None or (0 <= u.shield_from < 1440 and 0 <= u.shield_to < 1440)

    # Hexes: one owner at most, a real player, on land; nobody passes the cap by a claim, a capture or a purchase.
    assert set(w.hexes) == set(before.hexes)
    held, held_before = dict.fromkeys(w.users, 0), dict.fromkeys(w.users, 0)
    for cell, h in w.hexes.items():
        was = before.hexes[cell]
        if was.owner_id is not None:
            held_before[was.owner_id] += 1
        if h.owner_id is None:
            assert h.zone != "land" or not h.garrison_hp or was.owner_id is None
            continue
        assert is_id(h.owner_id) and h.owner_id in w.users and h.zone == "land"
        held[h.owner_id] += 1
        assert h.garrison_hp is None or 0 <= h.garrison_hp <= garrison_max(h, t)
        assert h.flip_progress >= 0 and (h.flip_user_id is None or h.flip_user_id in w.users)
        assert h.name is None or (isinstance(h.name, str) and h.name == " ".join(h.name.split()) and len(h.name) <= 24)
    for uid in w.users:
        assert held[uid] <= max(held_before[uid], t.hex_cap), f"player {uid} holds {held[uid]} hexes"

    # Contracts: never dropped, never renumbered, and a status only moves forward.
    assert set(before.contracts) <= set(w.contracts)
    working: dict[int, int] = {}
    for cid, c in w.contracts.items():
        old = before.contracts.get(cid)
        assert is_id(c.id) and c.id == cid and is_id(c.bot) and is_id(c.hirer)
        assert c.bot in w.users and w.users[c.bot].bot and c.hirer in w.users and c.bot != c.hirer
        assert c.kind in SERVICES and type(c.price) is int and c.price >= 0
        assert c.target_user is None or (is_id(c.target_user) and c.target_user in w.users)
        assert c.target_clan is None or is_id(c.target_clan)
        assert type(c.start) is int and (c.began is None) == (c.status in ("queued", "cancelled"))
        if old is None:
            # Hired this tick: waiting, started, or already cancelled by a later order of the same tick.
            assert c.status in ("queued", "active", "cancelled") and cid > max(before.contracts, default=0)
        else:
            assert c.status in NEXT_STATUS[old.status], f"contract {cid} went from {old.status} to {c.status}"
            assert (c.bot, c.hirer, c.kind, c.price, c.minutes) == (
                old.bot,
                old.hirer,
                old.kind,
                old.price,
                old.minutes,
            )
        if c.status == "active" and c.kind != "protect":
            working[c.bot] = working.get(c.bot, 0) + 1
    assert all(n == 1 for n in working.values()), "a bot is on two jobs at once"

    # Battles are logged between two players, with a result that adds up and a loser who is down.
    for b in out.battles:
        assert b.hex in w.hexes and b.attacker_unit in w.units and b.shield_absorbed >= 0
        r = b.result
        assert r.seed == b.seed.hex()
        assert b.defender_user != w.units[b.attacker_unit].user_id
        assert 0 <= r.attacker_hp_after <= r.attacker.hp and 0 <= r.defender_hp_after <= r.defender.hp
        assert (r.outcome is Outcome.ATTACKER_WON) == (r.defender_hp_after == 0)
        assert (r.outcome is Outcome.DEFENDER_WON) == (r.attacker_hp_after == 0)
        loser = {Outcome.ATTACKER_WON: b.defender_unit, Outcome.DEFENDER_WON: b.attacker_unit}.get(r.outcome)
        if loser is not None and t.respawn_timeout:  # with no timeout it is back on the map the same tick
            assert not w.units[loser].on_map, f"unit {loser} lost a battle and is still standing"


def test_the_tick_check_refuses_a_battle_log_that_does_not_match():
    near = sorted(h3.grid_ring(CENTRE, 1))[0]
    world = World(
        tick=0,
        hexes={c: Hex(h3=c, zone="land") for c in (CENTRE, near)},
        units={
            1: Unit(id=1, user_id=1, hex=CENTRE, hp=100, path=[near], progress=40.0),
            2: Unit(id=2, user_id=2, hex=near, hp=1),
        },
        users={1: User(id=1), 2: User(id=2)},
    )
    out = run_tick(world, [], b"property-secret", DEFAULT)
    check_tick(world, out, DEFAULT)
    (battle,) = out.battles
    other = Outcome.BOTH_WOUNDED if battle.result.outcome is not Outcome.BOTH_WOUNDED else Outcome.ATTACKER_WON
    battle.result = battle.result.model_copy(update={"outcome": other})
    with pytest.raises(AssertionError):
        check_tick(world, out, DEFAULT)


# fmt: off
@given(world=worlds(), t=st.sampled_from(TUNABLES), data=st.data())
# An offer too big to be a float, with a confirmed price: the price check once raised instead of answering.
@example(world=World(tick=0, hexes={CENTRE: Hex(h3=CENTRE, zone="land")}, units={1: Unit(id=1, user_id=1, hex=CENTRE, hp=100), 2: Unit(id=2, user_id=2, hex=CENTRE, hp=100)}, users={1: User(id=1), 2: User(id=2, bot=True)}), t=DEFAULT, data=[Order(id=1, user_id=1, kind="hire", payload={"bot": 2, "kind": "guard", "offer": 1e308, "max_price": 1}, seq=1), Order(id=2, user_id=1, kind="hire", payload={"bot": 2, "kind": "guard", "offer": "9" * 4300, "max_price": 1}, seq=2)])
# `true` where a player's or a clan's number belongs: it found player 1 and was then kept as the contract's bot.
@example(world=World(tick=0, hexes={CENTRE: Hex(h3=CENTRE, zone="land")}, units={1: Unit(id=1, user_id=1, hex=CENTRE, hp=100), 2: Unit(id=2, user_id=2, hex=CENTRE, hp=100)}, users={1: User(id=1, bot=True, clan_id=1), 2: User(id=2, subscriber=True, treasury=400_000)}), t=DEFAULT, data=[Order(id=1, user_id=2, kind="hire", payload={"bot": True, "kind": "guard"}, seq=1), Order(id=2, user_id=2, kind="nemesis", payload={"clan": True}, seq=2)])
def test_a_tick_takes_any_orders_and_keeps_the_books(world, t, data):
    orders = data if isinstance(data, list) else data.draw(order_batches(world), label="orders")
    untouched = copy.deepcopy(world)
    out = run_tick(world, orders, b"property-secret", t)  # must not raise, whatever the payloads hold
    assert world == untouched  # the tick works on its own copy
    check_tick(world, out, t, orders)
    # The world a tick leaves is one the next ticks can run on, with nothing queued.
    for _ in range(2):
        nxt = run_tick(out.world, [], b"property-secret", t)
        check_tick(out.world, nxt, t)
        out = nxt
# fmt: on


@given(world=worlds(), t=st.sampled_from(TUNABLES), data=st.data())
def test_a_tick_is_a_function_of_its_inputs(world, t, data):
    orders = data.draw(order_batches(world, max_size=4), label="orders")
    beacon = data.draw(st.none() | st.binary(min_size=1, max_size=8), label="beacon")
    # Both copies are taken before either tick runs, so the second tick starts from the same inputs as the first.
    world_a, orders_a = copy.deepcopy(world), copy.deepcopy(orders)
    world_b, orders_b = copy.deepcopy(world), copy.deepcopy(orders)
    a = run_tick(world_a, orders_a, b"property-secret", t, beacon)
    b = run_tick(world_b, orders_b, b"property-secret", t, beacon)
    assert world == world_b and orders == orders_b  # the inputs were not changed by a tick
    assert a.world == b.world and a.battles == b.battles and a.ledger == b.ledger
    assert a.bake_requests == b.bake_requests and a.order_results == b.order_results


# -- the confirmed price -------------------------------------------------------------------------------------------

any_price = st.one_of(
    st.integers(0, 200_000),
    st.integers(2**52 - 4, 2**54),  # where a float stops holding every whole number
    st.integers(),
    st.sampled_from([10**400, int(1.2e308), int(1.7e308)]),  # an absurd `offer`: at and past what a float holds
)


@st.composite
def priced(draw) -> tuple[int, int | float]:
    """A price in milli-coins and a confirmed price in coins: often within a milli-coin or two of each other."""
    price = draw(any_price)
    near = st.sampled_from([-1500, -1000, -2, -1, -0.5, 0, 0.5, 1, 2, 1000]).map(lambda d: (price + d) / 1000)
    whole = st.integers(-2, 2).map(lambda d: price // 1000 + d)
    limits = [whole, st.integers(), st.floats(allow_nan=False, allow_infinity=False), st.sampled_from([1e305, 1.5e305])]
    if abs(price) < 10**300:  # a price a float holds
        limits.append(near)
    return price, draw(st.one_of(limits))


@given(priced())
@example((12_400, 12.4))
@example((12_340, 12.3))
@example((int(1.2e308), 1e305))  # a limit whose milli-coins doubled exceed float max: once taken for no limit at all
@example((int(1.2e308), 1.8e305))  # a limit whose product with 1000 overflows to inf, covering the infinite branch
def test_the_confirmed_price_check_is_exact_for_a_price_of_any_size(case):
    """`over_price` refuses exactly when the price is more than half a milli-coin over the limit, where the limit is
    the confirmed coins times 1000 as a float computes it (so 12.4 covers 12400). Checked in exact fractions."""
    price, max_price = case
    limit = max_price * 1000
    if isinstance(limit, float) and math.isinf(limit):
        over = limit < 0  # a finite limit so large that its milli-coins are not: no price is over it
    else:
        over = Fraction(price) - Fraction(1, 2) > Fraction(limit)
    answer = over_price(price, max_price)
    assert (answer is not None) == over
    assert answer is None or answer.startswith("price changed: now ")
    if abs(price) <= 2**52:  # where the float comparison this replaced was exact, it gave the same answer
        assert over == (price - 0.5 > limit)


@given(price=any_price, junk=st.booleans() | st.sampled_from([math.nan, math.inf, -math.inf]) | st.text(max_size=5))
def test_a_confirmed_price_that_is_no_number_is_refused_and_none_is_no_limit(price, junk):
    assert over_price(price, junk) == "bad max_price"
    assert over_price(price, None) is None
