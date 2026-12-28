"""A looping tick worker survives one failed attempt. One tick still raises."""

import sys
from pathlib import Path

import psycopg
import pytest

from atlas_realms.tick import runner


class _Conn:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _argv(tmp_path: Path, *extra: str) -> list[str]:
    return ["runner", "--no-migrate", "--heartbeat", str(tmp_path / "heartbeat"), *extra]


def test_a_loop_keeps_ticking_after_an_engine_error_and_reconnects_when_the_database_drops(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    conns: list[_Conn] = []

    def connect(dsn: str | None = None) -> _Conn:
        conn = _Conn()
        conns.append(conn)
        return conn

    seen: list[_Conn] = []

    def run_once(conn: _Conn, **_kw: object) -> None:
        seen.append(conn)
        if len(seen) == 1:
            raise RuntimeError("engine")
        if len(seen) == 2:
            raise psycopg.OperationalError("server closed the connection")
        raise SystemExit("ticked")

    monkeypatch.setattr(runner, "connect", connect)
    monkeypatch.setattr(runner, "run_once", run_once)
    monkeypatch.setattr(runner.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(sys, "argv", _argv(tmp_path, "--loop"))
    with pytest.raises(SystemExit, match="ticked"):
        runner.main()
    assert (tmp_path / "heartbeat").exists()
    assert seen[0] is seen[1]  # an engine error keeps the connection
    assert seen[2] is not seen[1]  # a dropped database is replaced
    assert conns[0].closed and len(conns) == 2


def test_a_statement_error_is_rolled_back_before_the_next_tick(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A constraint violation aborts the transaction but does not drop the connection.

    `serve` must roll that session back (or replace it) before the next attempt. Otherwise every later
    statement fails with 'current transaction is aborted' while the heartbeat still advances.
    """

    class Conn:
        def __init__(self) -> None:
            self.closed = False
            self.aborted = False
            self.rollbacks = 0

        def close(self) -> None:
            self.closed = True

        def rollback(self) -> None:
            self.rollbacks += 1
            self.aborted = False

    conns: list[Conn] = []

    def connect(dsn: str | None = None) -> Conn:
        conn = Conn()
        conns.append(conn)
        return conn

    attempts: list[str] = []

    def run_once(conn: Conn, **_kw: object) -> None:
        if len(attempts) >= 4:
            raise SystemExit("stuck")
        if conn.aborted:
            attempts.append("aborted")
            raise RuntimeError("current transaction is aborted, commands ignored until end of transaction block")
        attempts.append("ok")
        if len(attempts) == 1:
            conn.aborted = True
            raise psycopg.IntegrityError("duplicate key value violates unique constraint")
        raise SystemExit("ticked")

    monkeypatch.setattr(runner, "connect", connect)
    monkeypatch.setattr(runner, "run_once", run_once)
    monkeypatch.setattr(runner.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(sys, "argv", _argv(tmp_path, "--loop"))
    with pytest.raises(SystemExit, match="ticked"):
        runner.main()
    assert attempts == ["ok", "ok"]
    # Rolled the live connection back, or replaced it, before the next attempt — not after another failure.
    assert conns[0].rollbacks >= 1 or len(conns) > 1
    assert (tmp_path / "heartbeat").exists()


def test_a_loop_keeps_ticking_when_reconnect_fails_during_a_database_outage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    conns: list[_Conn] = []
    connects = {"n": 0}

    def connect(dsn: str | None = None) -> _Conn:
        connects["n"] += 1
        if connects["n"] == 2:
            raise psycopg.OperationalError("connection refused")
        conn = _Conn()
        conns.append(conn)
        return conn

    seen: list[_Conn] = []

    def run_once(conn: _Conn, **_kw: object) -> None:
        seen.append(conn)
        if len(seen) == 1:
            raise psycopg.OperationalError("server closed the connection")
        raise SystemExit("ticked")

    monkeypatch.setattr(runner, "connect", connect)
    monkeypatch.setattr(runner, "run_once", run_once)
    monkeypatch.setattr(runner.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(sys, "argv", _argv(tmp_path, "--loop"))
    with pytest.raises(SystemExit, match="ticked"):
        runner.main()
    assert (tmp_path / "heartbeat").exists()
    assert connects["n"] == 3  # start, failed reconnect, later retry
    assert len(seen) == 2 and seen[1] is conns[1]
    assert conns[0].closed


def test_a_loop_retries_when_connect_and_migrate_fail_at_startup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A database that is down when the worker starts must not end a looping worker."""
    conns: list[_Conn] = []
    connects = {"n": 0}

    def connect(dsn: str | None = None) -> _Conn:
        connects["n"] += 1
        if connects["n"] == 1:
            raise psycopg.OperationalError("connection refused")
        conn = _Conn()
        conns.append(conn)
        return conn

    migrates = {"n": 0}

    def migrate(conn: _Conn) -> list[str]:
        migrates["n"] += 1
        if migrates["n"] == 1:
            raise psycopg.OperationalError("the database system is starting up")
        return []

    seen: list[_Conn] = []

    def run_once(conn: _Conn, **_kw: object) -> None:
        seen.append(conn)
        raise SystemExit("ticked")

    monkeypatch.setattr(runner, "connect", connect)
    monkeypatch.setattr(runner, "migrate", migrate)
    monkeypatch.setattr(runner, "run_once", run_once)
    monkeypatch.setattr(runner.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(sys, "argv", ["runner", "--heartbeat", str(tmp_path / "heartbeat"), "--loop"])
    with pytest.raises(SystemExit, match="ticked"):
        runner.main()
    assert (tmp_path / "heartbeat").exists()
    assert connects["n"] == 3  # refused, connected, replaced after migrate lost it
    assert migrates["n"] == 2
    assert seen == [conns[1]]
    assert conns[0].closed


def test_a_loop_retries_when_the_first_migration_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A migrate error that leaves the connection usable is still just one failed attempt."""
    conn = _Conn()
    migrates = {"n": 0}

    def migrate(_conn: _Conn) -> list[str]:
        migrates["n"] += 1
        if migrates["n"] == 1:
            raise RuntimeError("migration lock busy")
        return []

    def run_once(_conn: _Conn, **_kw: object) -> None:
        raise SystemExit("ticked")

    monkeypatch.setattr(runner, "connect", lambda dsn=None: conn)
    monkeypatch.setattr(runner, "migrate", migrate)
    monkeypatch.setattr(runner, "run_once", run_once)
    monkeypatch.setattr(runner.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(sys, "argv", ["runner", "--heartbeat", str(tmp_path / "heartbeat"), "--loop"])
    with pytest.raises(SystemExit, match="ticked"):
        runner.main()
    assert migrates["n"] == 2
    assert (tmp_path / "heartbeat").exists()


def test_one_tick_still_raises_when_startup_connect_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def connect(dsn: str | None = None) -> _Conn:
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(runner, "connect", connect)
    monkeypatch.setattr(sys, "argv", _argv(tmp_path))
    with pytest.raises(psycopg.OperationalError, match="connection refused"):
        runner.main()


def test_one_tick_still_raises_and_the_heartbeat_is_still_touched(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def run_once(_conn: _Conn, **_kw: object) -> None:
        raise RuntimeError("engine")

    monkeypatch.setattr(runner, "connect", lambda dsn=None: _Conn())
    monkeypatch.setattr(runner, "run_once", run_once)
    monkeypatch.setattr(sys, "argv", _argv(tmp_path))
    with pytest.raises(RuntimeError, match="engine"):
        runner.main()
    assert (tmp_path / "heartbeat").exists()


def _warnings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    logged: list[str] = []

    def warning(event: str, **_kw: object) -> None:
        logged.append(event)

    monkeypatch.setattr(runner.log, "warning", warning)
    return logged


def test_a_heartbeat_touch_failure_does_not_stop_the_loop(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen = 0

    def run_once(_conn: _Conn, **_kw: object) -> None:
        nonlocal seen
        seen += 1
        if seen == 1:
            return
        raise SystemExit("ticked")

    logged = _warnings(monkeypatch)
    monkeypatch.setattr(runner, "connect", lambda dsn=None: _Conn())
    monkeypatch.setattr(runner, "run_once", run_once)
    monkeypatch.setattr(runner.time, "sleep", lambda _seconds: None)
    # Parent directory is missing, so Path.touch() raises FileNotFoundError (an OSError).
    monkeypatch.setattr(sys, "argv", _argv(tmp_path / "missing", "--loop"))
    with pytest.raises(SystemExit, match="ticked"):
        runner.main()
    assert seen == 2
    assert logged.count("heartbeat_touch_failed") == 2


def test_a_heartbeat_touch_failure_does_not_mask_the_tick_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def run_once(_conn: _Conn, **_kw: object) -> None:
        raise RuntimeError("engine")

    logged = _warnings(monkeypatch)
    monkeypatch.setattr(runner, "connect", lambda dsn=None: _Conn())
    monkeypatch.setattr(runner, "run_once", run_once)
    monkeypatch.setattr(sys, "argv", _argv(tmp_path / "missing"))
    with pytest.raises(RuntimeError, match="engine"):
        runner.main()
    assert logged == ["heartbeat_touch_failed"]
