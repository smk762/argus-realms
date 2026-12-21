"""Run ticks against the database.

    python -m atlas_realms.tick.runner                              # one tick (for cron)
    python -m atlas_realms.tick.runner --loop                       # tick on every tick_seconds boundary
    python -m atlas_realms.tick.runner --loop --region cook-strait  # one region of the shared world (its own database)

Each tick is one transaction under a transaction-level advisory lock. If the lock is taken
(the previous tick is still running) the tick is skipped, never overlapped. After loading its
orders the tick waits for the next drand round and mixes it into its battle seeds; if no relay
has it, the tick is skipped too and the orders wait for the next one.

A worker that dies mid-tick loses nothing: the transaction rolls back, and whichever process ticks next loads the
same state and orders from the database. On Kubernetes each region runs one of these (`deploy/k8s/`); `--heartbeat`
names a file touched after every tick attempt, which the liveness probe reads.
"""

import argparse
import datetime as dt
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

import psycopg
import structlog
from psycopg.types.json import Jsonb

from atlas_realms.db import connect, migrate
from atlas_realms.regions import region_dsn
from atlas_realms.rules.beacon import Beacon
from atlas_realms.rules.tunables import DEFAULT, Tunables
from atlas_realms.tick.beacon import BeaconUnavailable, next_beacon
from atlas_realms.tick.engine import run_tick
from atlas_realms.tick.store import daily_secret, load_world, save

log = structlog.get_logger()

LOCK_KEY = int.from_bytes(b"ATLRTICK", "big") & 0x7FFF_FFFF_FFFF_FFFF


@dataclass(frozen=True, slots=True)
class TickReport:
    tick: int
    duration_ms: int
    orders: int
    battles: int
    bake_requests: int


def run_once(
    conn: psycopg.Connection,
    t: Tunables = DEFAULT,
    now: dt.datetime | None = None,
    beacon: Callable[[float], Beacon] = next_beacon,
) -> TickReport | None:
    """One tick. Returns None when another tick holds the lock or the beacon can't be had.

    `beacon(loaded_at)` returns the first drand round after the orders were loaded (tests pass a stub).
    """
    now = now or dt.datetime.now(dt.UTC)
    start = time.perf_counter()
    with conn.transaction():
        if not conn.execute("SELECT pg_try_advisory_xact_lock(%s)", (LOCK_KEY,)).fetchone()[0]:
            log.warning("tick_skipped", reason="previous tick still running")
            return None
        world, orders = load_world(conn, t)
        try:
            b = beacon(time.time())
        except BeaconUnavailable as e:
            log.warning("tick_skipped", reason=str(e))
            return None
        tick = world.tick + 1
        conn.execute("INSERT INTO ticks (id, tunables) VALUES (%s, %s)", (tick, Jsonb(t.model_dump(mode="json"))))
        conn.execute(
            "INSERT INTO tick_beacons (tick, round, signature, randomness) VALUES (%s, %s, %s, %s)",
            (tick, b.round, b.signature, b.randomness),
        )
        out = run_tick(world, orders, daily_secret(conn, now.date()), t, b.randomness)
        save(conn, world, out, tick)
        ms = round((time.perf_counter() - start) * 1000)
        conn.execute("UPDATE ticks SET finished_at = clock_timestamp(), duration_ms = %s WHERE id = %s", (ms, tick))
    report = TickReport(tick, ms, len(orders), len(out.battles), len(out.bake_requests))
    log.info("tick", **asdict(report))
    return report


def _connection_lost(conn: psycopg.Connection, exc: BaseException) -> bool:
    """True when `conn` cannot run another tick (a restart, a dropped connection, a closed handle)."""
    if isinstance(exc, psycopg.OperationalError | psycopg.InterfaceError):
        return True
    return bool(getattr(conn, "closed", True))


def serve(
    connect_db: Callable[[], psycopg.Connection],
    *,
    loop: bool,
    heartbeat: Path | None = None,
    migrate_first: bool = True,
    period: float = DEFAULT.tick_seconds,
    sleep: Callable[[float], None] = time.sleep,
    run: Callable[[psycopg.Connection], TickReport | None] = run_once,
) -> None:
    """Tick once, or forever when `loop` is set.

    One failed attempt does not end a looping worker: the error is logged, a dead connection is replaced, a live
    one is rolled back (a failed statement leaves its transaction aborted), and the next boundary tries again. A
    failure to connect or migrate at startup is the same kind of attempt, so a database that is not up yet does not
    kill the worker. The heartbeat is touched after every attempt, including a failed one, so a liveness probe still
    sees a worker that is retrying. A failure to touch it is logged and does not end the worker or replace the tick
    error. A single tick (no `loop`) still raises, for cron.
    """
    conn = None
    migrated = not migrate_first
    try:
        while True:
            try:
                if conn is None:
                    conn = connect_db()
                if not migrated:
                    migrate(conn)
                    migrated = True
                run(conn)
            except Exception as exc:
                log.exception("tick_failed")
                if not loop:
                    raise
                if conn is not None and _connection_lost(conn, exc):
                    try:
                        conn.close()
                    except Exception:
                        log.warning("tick_close_failed")
                    try:
                        conn = connect_db()
                    except Exception:
                        log.exception("tick_reconnect_failed")
                        conn = None
                elif conn is not None:
                    # A constraint or statement error aborts the open transaction but leaves the session up.
                    # Roll back before the next attempt, or PostgreSQL rejects every later statement with
                    # "current transaction is aborted" while the heartbeat still looks healthy.
                    try:
                        conn.rollback()
                    except Exception:
                        log.warning("tick_rollback_failed")
            finally:
                if heartbeat is not None:
                    try:
                        heartbeat.touch()
                    except Exception as exc:
                        # A missing or read-only heartbeat path must not replace the tick error or end the loop.
                        log.warning("heartbeat_touch_failed", error=str(exc))
            if not loop:
                return
            sleep(period - time.time() % period)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                log.warning("tick_close_failed")


def main() -> None:
    p = argparse.ArgumentParser(description="Run game ticks")
    p.add_argument("--loop", action="store_true", help="Keep ticking on every tick_seconds boundary")
    p.add_argument("--region", help="Tick this region's database (atlas_realms.regions) instead of ATLAS_REALMS_DSN's")
    p.add_argument("--no-migrate", action="store_true", help="Don't apply migrations first (a deploy job did)")
    p.add_argument("--heartbeat", type=Path, help="File to touch after every tick attempt (for a liveness probe)")
    a = p.parse_args()
    if a.region:
        structlog.contextvars.bind_contextvars(region=a.region)
    dsn = region_dsn(a.region) if a.region else None
    serve(
        lambda: connect(dsn),
        loop=a.loop,
        heartbeat=a.heartbeat,
        migrate_first=not a.no_migrate,
        sleep=time.sleep,
        run=run_once,
    )


if __name__ == "__main__":
    main()
