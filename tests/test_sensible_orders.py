"""`sensible_orders` promises a march on another unit. The move branch must be that order, not a random user
sent to a hex some unit merely records."""

from hypothesis import given

from atlas_realms.tick.world import Hex, Unit, User, World
from tests.test_engine_properties import CELLS, sensible_orders

# Two armies share a hex, a third stands elsewhere, one unit is off the map, and one player has no unit.
# A march is only an on-map owner's step onto the other occupied hex — not their own, and not the fallen unit's.
_SHARED, _OTHER, _FALLEN = CELLS[0], CELLS[1], CELLS[2]
MARCH_WORLD = World(
    tick=0,
    hexes={c: Hex(h3=c, zone="land") for c in (_SHARED, _OTHER, _FALLEN)},
    units={
        1: Unit(id=1, user_id=1, hex=_SHARED, hp=100),
        2: Unit(id=2, user_id=2, hex=_SHARED, hp=90),
        3: Unit(id=3, user_id=3, hex=_FALLEN, hp=0, respawn_deadline=1),
        5: Unit(id=5, user_id=5, hex=_OTHER, hp=80),
    },
    users={i: User(id=i) for i in (1, 2, 3, 4, 5)},
)


def is_owners_march(world: World, order: tuple) -> bool:
    """The actor owns an on-map unit, and `to` is a hex another unit occupies that theirs do not."""
    player, kind, payload = order
    if kind != "move" or not isinstance(payload, dict):
        return False
    if not any(u.user_id == player and u.on_map for u in world.units.values()):
        return False
    to = payload.get("to")
    own = any(u.on_map and u.user_id == player and u.hex == to for u in world.units.values())
    other = any(u.on_map and u.user_id != player and u.hex == to for u in world.units.values())
    return other and not own


@given(sensible_orders(MARCH_WORLD))
def test_sensible_move_is_the_owners_march_on_another_unit(order):
    """Drawing a move from every user onto every unit hex (including the mover's own, or a hex where nobody
    stands) is not the march the strategy's docstring describes."""
    assert is_owners_march(MARCH_WORLD, order)
