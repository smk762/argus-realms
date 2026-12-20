"""Fetch the drand round a tick mixes into its battle seeds. The I/O half of `rules.beacon`.

The runner calls `next_beacon(loaded_at)` after loading the tick's orders, so the round is one that
did not exist when the orders were fixed. It waits for the round (at most `PERIOD` seconds away) and
tries each relay in turn. If none answers within `WAIT` seconds it raises `BeaconUnavailable` and
the runner skips the tick; the orders stay pending for the next one.
"""

import http.client
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import structlog

from atlas_realms.rules.beacon import CHAIN_HASH, Beacon, matches, round_after, round_time, verified

log = structlog.get_logger()

RELAYS = (
    "https://api.drand.sh",
    "https://api2.drand.sh",
    "https://api3.drand.sh",
    "https://drand.cloudflare.com",
)
WAIT = 10.0  # seconds past the round's publish time before giving up
TIMEOUT = 3.0  # per socket operation
TOTAL = 5.0  # per relay, from the name lookup to the last byte: a reply that trickles in never trips TIMEOUT
USER_AGENT = "atlas-realms-tick"
MAX_BODY = 1 << 20  # bytes; a beacon reply is a few hundred, so a bigger body is a misbehaving relay


class BeaconUnavailable(RuntimeError):
    pass


def _read(req: urllib.request.Request) -> bytes:
    """The reply's body, at most `MAX_BODY` + 1 bytes of it, or TimeoutError once `TOTAL` seconds have gone.

    Neither urllib nor the name lookup has a limit on the whole exchange, so it runs on a thread of its own, which is
    left behind when the time is up. A daemon thread doesn't keep the worker from exiting, and the proxy ends its
    connection (`tick.proxy.MAX_TUNNEL`).
    """
    out: list[bytes | Exception] = []

    def run() -> None:
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                out.append(resp.read(MAX_BODY + 1))
        except Exception as e:  # noqa: BLE001 - raised again by the caller's thread
            out.append(e)

    thread = threading.Thread(target=run, name="beacon-fetch", daemon=True)
    thread.start()
    thread.join(TOTAL)
    if not out:
        raise TimeoutError(f"no whole reply within {TOTAL} s")
    if isinstance(out[0], Exception):
        raise out[0]
    return out[0]


def fetch(r: int, relay: str) -> Beacon | None:
    """Round `r` from one relay, or None if it isn't out yet or the reply doesn't check out."""
    url = f"{relay}/{CHAIN_HASH}/public/{r}"
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):  # urllib also opens file:, ftp: and data:
        raise ValueError(f"refusing a non-http(s) relay: {relay!r}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        raw = _read(req)
        if len(raw) > MAX_BODY:
            raise ValueError(f"reply over {MAX_BODY} bytes")
        body = json.loads(raw)
    except (OSError, http.client.HTTPException, ValueError) as e:  # URLError and timeouts are OSErrors
        log.debug("beacon_fetch_failed", relay=relay, round=r, error=str(e))
        return None
    try:
        b = Beacon(round=int(body["round"]), signature=bytes.fromhex(body["signature"]))
        ok = b.round == r and matches(b, body["randomness"]) and verified(b)
    except (AttributeError, KeyError, TypeError, ValueError):
        ok = False
    if not ok:
        log.warning("beacon_bad_reply", relay=relay, round=r)
        return None
    return b


def next_beacon(loaded_at: float) -> Beacon:
    """The first round published after `loaded_at` (unix seconds)."""
    r = round_after(loaded_at)
    deadline = round_time(r) + WAIT
    while True:
        wait = round_time(r) - time.time()
        if wait > 0:
            time.sleep(wait)
        for relay in RELAYS:
            if b := fetch(r, relay):
                return b
        if time.time() >= deadline:
            raise BeaconUnavailable(f"drand round {r} not available from any relay")
        time.sleep(0.5)
