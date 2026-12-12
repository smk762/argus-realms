"""Model-based test of a solo game (`solo.Session`): hypothesis plays random sequences of everything a player can
do (each order kind with sensible and senseless payloads, stepping, letting the clock run, pausing, resuming,
changing speed, reading the state) against real bots, and after every action compares the session with a small
model of what it should be.

The model is independent of the session's code: its own clock (how many ticks a stretch of wall time is worth), its
own count of queued orders, its own list of answered orders, and its own books, kept from the ledger of every tick
the session ran. Checked throughout:
- every tick the session runs passes `check_tick` (tests/test_engine_properties.py): no coin below zero or off the
  ledger, HP within 0..max, an owner on every owned hex and nobody past the cap, contracts only moving forward
- the ledger since the game began adds up to every player's treasury
- the game clock is the model's: paused time is never played, a long absence is caught up in bounded steps
- an order is queued or refused as the model expects, and answered exactly once
- the state a client reads is plain JSON and agrees with the world
"""

import json
import math

import h3
import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    invariant,
    precondition,
    rule,
    run_state_machine_as_test,
)

from atlas_realms import solo
from atlas_realms.rules.classes import CLASSES
from atlas_realms.rules.tunables import DEFAULT
from atlas_realms.tick.engine import MODES, SERVICES
from atlas_realms.tick.world import Hex, World
from tests.test_engine_properties import CENTRE, KINDS, check_tick, json_values, payloads

MAP = sorted(h3.grid_disk(CENTRE, 3))
EDGE = sorted(h3.grid_ring(CENTRE, 3))
HUMAN = 1
# The model's own copies of the session's limits (solo.PACE, MAX_CATCH_UP, MAX_PENDING, RESULTS): a change to one
# of them is a change to the game and should be made here too.
PACE, CATCH_UP, QUEUE, ANSWERS_KEPT = 1.5, 120, 100, 50
SPEEDS = [0.75, 1.5, 3.0, 6.0]  # tick_every; over PACE each is a period floats hold exactly (0.5 s to 4 s)
# A walk fast enough that a hex is a tick or two, so a short game sees claims, fights, captures and contracts.
RULESETS = [
    DEFAULT.model_copy(update={"walk_kmh": 1100.0}),
    DEFAULT.model_copy(update={"walk_kmh": 1100.0, "start_coins": 60, "l_walk": 20, "l_march": 150}),
    DEFAULT.model_copy(update={"walk_kmh": 2500.0, "start_coins": 200, "treasury_cap": 260_000, "respawn_timeout": 2}),
]
# After "queued" a contract may be anything; once active it can only end; an ended one never changes.
REACHABLE = {
    "queued": {"queued", "active", "done", "broken", "cancelled"},
    "active": {"active", "done", "broken"},
    "done": {"done"},
    "broken": {"broken"},
    "cancelled": {"cancelled"},
}

cells = st.sampled_from(MAP)
picks = st.integers(0, 10_000)  # an index into whatever the world holds right now
prices = st.none() | st.sampled_from([0, 0.1, 2.5, 5, 30, 1000]) | json_values


def small_world() -> World:
    """37 hexes: two spawns on opposite edges, a little water, every income tier."""
    hexes = {c: Hex(h3=c, zone="land", tier=1 + i % 5) for i, c in enumerate(MAP)}
    hexes[EDGE[0]].zone = hexes[EDGE[9]].zone = "spawn"
    hexes[EDGE[4]].zone = hexes[EDGE[13]].zone = "water"
    return World(tick=0, hexes=hexes, units={}, users={})


class SoloGame(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.real_tick = solo.run_tick
        solo.run_tick = self._tick  # the session's ledger is not kept anywhere: read it as each tick runs
        self.s: solo.Session | None = None

    def teardown(self) -> None:
        solo.run_tick = self.real_tick

    def _tick(self, world, orders, secret, t, *a, **kw):
        out = self.real_tick(world, orders, secret, t, *a, **kw)
        check_tick(world, out, t, orders)
        for e in out.ledger:
            self.booked[e.user_id] += e.amount
        self.ticks += 1
        mine = sorted(o.id for o in orders if o.user_id == HUMAN)
        assert mine == self.queued, "the tick ran with other orders than the player queued"
        self.answered += mine
        self.queued = []
        return out

    @initialize(
        t=st.sampled_from(RULESETS),
        roster=st.lists(st.sampled_from(sorted(solo.PERSONALITIES)), min_size=1, max_size=4),
        unit_class=st.sampled_from(sorted(CLASSES)),
        subscriber=st.booleans(),
        speed=st.sampled_from(SPEEDS),
        seed=st.binary(min_size=1, max_size=8),
    )
    def new_game(self, t, roster, unit_class, subscriber, speed, seed) -> None:
        self.s = solo.Session.new(
            small_world(), "model", unit_class, tuple(roster), subscriber, t=t, tick_every=speed, secret=seed
        )
        self.s._last = 0.0  # the wall clock is the test's, as it is the browser's (arena_bridge passes `now`)
        self.now = self.last = 0.0
        self.speed, self.paused = speed, False
        self.ticks = 0
        self.queued: list[int] = []
        self.answered: list[int] = []
        self.next_id = 1
        self.start = {uid: u.treasury for uid, u in self.s.world.users.items()}
        self.booked = dict.fromkeys(self.start, 0)
        self.status: dict[int, str] = {}
        self.cap = self.s.t.hex_cap

    # -- orders ------------------------------------------------------------------------------------------------

    def _submit(self, kind: str, payload: dict) -> None:
        cls = payload.get("class")
        refused = (kind == "class" and not (isinstance(cls, str) and cls in CLASSES)) or len(self.queued) >= QUEUE
        if refused:
            with pytest.raises(ValueError):
                self.s.submit(kind, payload)
            return
        oid = self.s.submit(kind, payload)
        assert oid >= self.next_id, "an order id was reused"
        self.next_id = oid + 1
        self.queued.append(oid)

    def _bot(self, pick: int) -> int:
        return self.s.bots[pick % len(self.s.bots)].user_id

    def _hex_of(self, pick: int, owner) -> str:
        """A hex owned by `owner` (a player id, or "bot"), else any hex."""
        w = self.s.world
        own = sorted(
            c
            for c, h in w.hexes.items()
            if h.owner_id is not None and (w.users[h.owner_id].bot if owner == "bot" else h.owner_id == owner)
        )
        return (own or MAP)[pick % len(own or MAP)]

    @rule(to=cells | st.sampled_from(["", "not-a-hex", h3.grid_ring(CENTRE, 5)[0]]))
    def move(self, to) -> None:
        self._submit("move", {"to": to})

    @rule(pick=picks)
    def march_on_a_bot(self, pick) -> None:
        self._submit("move", {"to": self.s.world.units[self._bot(pick)].hex})

    @rule()
    def cancel(self) -> None:
        self._submit("cancel", {})

    @rule(mode=st.sampled_from(MODES) | json_values)
    def mode(self, mode) -> None:
        self._submit("mode", {"mode": mode})

    @rule(to=st.sampled_from([EDGE[0], EDGE[9], EDGE[1]]) | json_values)
    def respawn(self, to) -> None:
        self._submit("respawn", {"to": to})

    @rule(name=st.sampled_from(sorted(CLASSES)) | json_values)
    def swap_class(self, name) -> None:
        self._submit("class", {"class": name})

    @rule(pick=picks, hp=st.none() | st.integers(-5, 120) | json_values, max_price=prices)
    def repair(self, pick, hp, max_price) -> None:
        self._submit("repair", {"hex": self._hex_of(pick, HUMAN), "hp": hp, "max_price": max_price})

    @rule(on=st.booleans() | json_values)
    def shield(self, on) -> None:
        self._submit("shield", {"on": on})

    @rule(start=st.none() | st.integers(-3, 3000) | json_values, stop=st.none() | st.integers(-3, 3000) | json_values)
    def schedule_shield(self, start, stop) -> None:
        self._submit("shield_schedule", {"from": start, "to": stop})

    @rule(
        pick=picks,
        kind=st.sampled_from(SERVICES) | json_values,
        whom=st.none() | st.integers(0, 6) | json_values,
        offer=st.none() | st.integers(-5, 400) | json_values,
        start=st.none() | st.integers(0, 60) | json_values,
        max_price=prices,
    )
    def hire(self, pick, kind, whom, offer, start, max_price) -> None:
        payload = {"bot": self._bot(pick), "kind": kind, "target": whom, "offer": offer, "max_price": max_price}
        if isinstance(start, int) and not isinstance(start, bool):
            start += self.s.world.tick  # a scheduled start is a tick number
        self._submit("hire", {**payload, "start": start})

    @rule(pick=picks, kind=st.sampled_from(SERVICES), whom=picks, later=st.sampled_from([0, 0, 3, 40]))
    def hire_at_the_asking_price(self, pick, kind, whom, later) -> None:
        payload = {"bot": self._bot(pick), "kind": kind, "target": self._bot(whom)}
        self._submit("hire", {**payload, "start": self.s.world.tick + later} if later else payload)

    @rule(pick=picks, junk=json_values)
    def cancel_contract(self, pick, junk) -> None:
        ids = sorted(self.s.world.contracts)
        self._submit("cancel_contract", {"id": ids[pick % len(ids)] if ids and pick % 4 else junk})

    @rule(pick=picks, max_price=prices)
    def buy_city(self, pick, max_price) -> None:
        self._submit("buy_city", {"hex": self._hex_of(pick, "bot"), "max_price": max_price})

    @rule(pick=picks)
    def buy_city_at_the_asking_price(self, pick) -> None:
        self._submit("buy_city", {"hex": self._hex_of(pick, "bot")})

    @rule(pick=picks, name=st.text(max_size=30) | json_values)
    def rename(self, pick, name) -> None:
        self._submit("rename", {"hex": self._hex_of(pick, HUMAN), "name": name})

    @rule(user=st.none() | st.integers(0, 6) | json_values, clan=st.none() | json_values)
    def nemesis(self, user, clan) -> None:
        self._submit("nemesis", {"user": user, "clan": clan})

    @rule(on=st.booleans() | json_values)
    def hunt(self, on) -> None:
        self._submit("hunt", {"on": on})

    @rule(user=st.integers(0, 6) | json_values)
    def pursue(self, user) -> None:
        self._submit("pursue", {"user": user})

    @rule(kind=st.sampled_from(KINDS) | st.text(max_size=8), payload=payloads)
    def anything(self, kind, payload) -> None:
        self._submit(kind, payload)

    @rule(n=st.integers(30, 70))
    def flood(self, n) -> None:
        """More orders than one tick takes: the queue fills and then refuses."""
        for _ in range(n):
            self._submit("cancel", {})

    # -- time --------------------------------------------------------------------------------------------------

    @rule(n=st.integers(1, 6))
    def step(self, n) -> None:
        before = self.ticks
        for _ in range(n):
            self.s.step()
        assert self.ticks == before + n

    @rule(quarters=st.integers(0, 60) | st.sampled_from([400, 2000]))
    def let_the_clock_run(self, quarters) -> None:
        """Wall time passes and a request arrives: the session plays the ticks that are due, at most CATCH_UP."""
        self.now += quarters / 4
        before = self.ticks
        ran = self.s.catch_up(self.now)
        if self.paused:
            expected, self.last = 0, self.now
        else:
            period = self.speed / PACE
            due = math.floor((self.now - self.last) / period)
            expected = min(due, CATCH_UP)
            # Past the limit the backlog is dropped, not owed; short of it the part of a period left over still counts.
            self.last = self.now if due > CATCH_UP else self.last + due * period
        assert ran == expected == self.ticks - before
        assert self.s.catch_up(self.now) == 0  # asking again at the same moment plays nothing more

    @rule(paused=st.booleans(), speed=st.none() | st.sampled_from(SPEEDS))
    def control(self, paused, speed) -> None:
        """The pause button and the speed setting, as the API applies them: after catching up to now."""
        self.let_the_clock_run(0)
        self.s.paused = self.paused = paused
        if speed is not None:
            self.s.tick_every = self.speed = speed

    # -- reading -----------------------------------------------------------------------------------------------

    @rule(since=st.integers(-5, 400))
    def read(self, since) -> None:
        """What the client polls. Reading changes nothing and is plain JSON (no NaN, nothing a browser can't parse)."""
        s, w = self.s, self.s.world
        state = json.loads(json.dumps(s.state(), allow_nan=False))
        assert state["tick"] == w.tick == self.ticks and state["paused"] is self.paused
        assert state["tick_every"] == self.speed and state["hex_cap"] == self.cap
        assert [p["id"] for p in state["players"]] == sorted(w.users)
        for p in state["players"]:
            assert p["treasury"] == w.users[p["id"]].treasury / 1000 >= 0
            assert 0 <= p["hexes"] <= self.cap
        assert [h["h3"] for h in state["hexes"]] == sorted(w.hexes)  # each hex once, so one owner each
        assert sum(p["hexes"] for p in state["players"]) == sum(h["owner"] is not None for h in state["hexes"])
        for u in state["units"]:
            assert 0 <= u["hp"] <= s.t.max_hp and 0 <= u["shield"] <= u["shield_max"]
            assert (u["respawn_in"] is None) == u["on_map"]
        assert set(state["results"]) <= {str(i) for i in self.answered}
        for c in state["contracts"]:
            assert c["status"] == w.contracts[c["id"]].status and c["price"] >= 0
        json.dumps(s.report(since), allow_nan=False)
        json.dumps(s.odds(), allow_nan=False)
        json.dumps(s.fog(), allow_nan=False)
        assert (w.tick, self.ticks) == (s.world.tick, state["tick"])

    @precondition(lambda self: self.s is not None)
    @invariant()
    def the_session_agrees_with_the_model(self) -> None:
        s, w = self.s, self.s.world
        assert w.tick == self.ticks
        assert [o.id for o in s._pending] == self.queued and len(self.queued) <= QUEUE
        # Every order the player queued is answered once its tick has run; only the latest answers are kept.
        assert list(s.results) == self.answered[-ANSWERS_KEPT:]
        assert all(isinstance(r, str) and r for r in s.results.values())
        assert s.paused is self.paused and s.tick_every == self.speed and s._last == self.last
        assert s.t.hex_cap == self.cap

    @precondition(lambda self: self.s is not None)
    @invariant()
    def the_books_balance(self) -> None:
        w = self.s.world
        held = dict.fromkeys(w.users, 0)
        for h in w.hexes.values():
            if h.owner_id is not None:
                held[h.owner_id] += 1
        for uid, user in w.users.items():
            assert user.treasury >= 0
            assert user.treasury == self.start[uid] + self.booked[uid], f"player {uid}'s treasury is not its ledger"
            assert held[uid] <= self.cap
        for u in w.units.values():
            assert 0 <= u.hp <= self.s.t.max_hp
        for cid, c in w.contracts.items():
            assert c.status in REACHABLE[self.status.get(cid, "queued")], f"contract {cid} went back to {c.status}"
            self.status[cid] = c.status
        assert set(self.status) == set(w.contracts)  # a contract, once made, is never dropped


def test_a_solo_game_keeps_its_rules_whatever_the_player_does():
    # The profile's number of games (conftest.py; `HYPOTHESIS_PROFILE=deep` plays thousands), each up to 50 actions.
    run_state_machine_as_test(SoloGame, settings=settings(stateful_step_count=50))
