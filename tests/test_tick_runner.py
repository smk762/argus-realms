"""`serve`'s retry loop, with fake connections (no database)."""

import psycopg
import pytest

from atlas_realms.tick.runner import serve


class FakeConn:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class Stop(Exception):
    pass


def test_a_failed_reconnect_does_not_end_a_looping_worker(tmp_path) -> None:
    conns: list[FakeConn] = []
    connects = iter(["ok", "down", "ok"])

    def connect_db() -> FakeConn:
        if next(connects) == "down":
            raise psycopg.OperationalError("database is down")
        conns.append(FakeConn())
        return conns[-1]

    ran: list[FakeConn] = []

    def run(conn: FakeConn) -> None:
        ran.append(conn)
        if len(ran) == 1:
            raise psycopg.OperationalError("connection lost")

    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) > 3:
            raise Stop

    beat = tmp_path / "heartbeat"
    with pytest.raises(Stop):
        serve(connect_db, loop=True, heartbeat=beat, migrate_first=False, sleep=sleep, run=run)

    assert len(conns) == 2  # the dead connection was replaced once the database came back
    assert ran[0] is conns[0] and ran[-1] is conns[1]
    assert all(c.closed for c in conns)
    assert beat.exists()
