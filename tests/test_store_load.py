"""load_world must not keep land, units or orders of a soft-deleted user: the tick would KeyError on w.users."""

from atlas_realms.tick.store import load_world


class _Result:
    def __init__(self, rows, one=None):
        self._rows = rows
        self._one = one

    def fetchone(self):
        return self._one

    def __iter__(self):
        return iter(self._rows)


class _Conn:
    def execute(self, sql, *_a):
        if "FROM ticks" in sql:
            return _Result([], one=(1,))
        if "FROM hexes" in sql:
            return _Result(
                [
                    (
                        "abc",
                        "z",
                        "flat",
                        1,
                        True,
                        7,
                        1,
                        None,
                        0,
                        True,
                        0,
                        "city",
                    )
                ]
            )
        if "FROM units" in sql:
            if "deleted_at" not in sql:
                return _Result(
                    [
                        (
                            1,
                            7,
                            "abc",
                            10,
                            [],
                            0,
                            "idle",
                            0,
                            0,
                            None,
                            None,
                            0,
                            "tank",
                            0,
                            0,
                            0,
                            False,
                            0,
                            0,
                            False,
                            None,
                            None,
                            None,
                            False,
                            False,
                            False,
                            None,
                        )
                    ]
                )
            return _Result([])
        if "FROM users" in sql:
            return _Result([])
        if "FROM chunks" in sql:
            return _Result([])
        if "FROM orders" in sql:
            return _Result([(9, 7, "move", {})])
        if "FROM contracts" in sql:
            return _Result([])
        raise AssertionError(sql)


def test_load_world_drops_a_soft_deleted_users_land_units_and_orders():
    world, orders = load_world(_Conn())
    assert world.users == {}
    assert world.units == {}
    assert world.hexes["abc"].owner_id is None
    assert world.hexes["abc"].is_user_capital is False
    assert orders == []
