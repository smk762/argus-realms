import http.client

import pytest

from atlas_realms.rules import beacon as rb
from atlas_realms.rules.beacon import Beacon, matches, round_after, round_at, round_time
from atlas_realms.tick import beacon as tb

# A real quicknet round, as api.drand.sh served it.
ROUND = 33769379
SIGNATURE = bytes.fromhex(
    "b46f67e956db2779d85f02754ec57193760c79e3826e12d6680653de9491e48f90d84dd494f762e95f02a48a2a7bbfcd"
)
RANDOMNESS = "9bd369906c3627e9d643ecfd0d7967a8e78e14fd557aa2e6665c89978e2e8e8c"
PUBLISHED = 1794111501


def test_a_round_is_kept_only_when_its_signature_verifies():
    assert rb.verified(Beacon(ROUND, SIGNATURE))
    assert not rb.verified(Beacon(ROUND + 1, SIGNATURE))
    assert not rb.verified(Beacon(0, SIGNATURE))
    assert not rb.verified(Beacon(2**64, SIGNATURE))  # does not fit the eight bytes that are signed
    forged = SIGNATURE[:-1] + bytes([SIGNATURE[-1] ^ 0x01])
    assert not rb.verified(Beacon(ROUND, forged))
    assert not rb.verified(Beacon(ROUND, SIGNATURE + b"\x00"))


def test_fetch_rejects_a_signature_that_only_hashes_to_the_advertised_randomness(monkeypatch):
    import hashlib
    import io
    import json

    forged = SIGNATURE[:-1] + bytes([SIGNATURE[-1] ^ 0x01])
    body = {"round": ROUND, "signature": forged.hex(), "randomness": hashlib.sha256(forged).hexdigest()}
    monkeypatch.setattr(tb.urllib.request, "urlopen", lambda req, timeout: io.BytesIO(json.dumps(body).encode()))
    assert tb.fetch(ROUND, "https://relay") is None


def test_randomness_is_sha256_of_signature():
    b = Beacon(ROUND, SIGNATURE)
    assert b.randomness.hex() == RANDOMNESS
    assert matches(b, RANDOMNESS.upper())
    assert not matches(Beacon(ROUND, SIGNATURE[:-1] + b"\x00"), RANDOMNESS)


def test_round_arithmetic():
    assert round_time(1) == rb.GENESIS
    assert round_time(ROUND) == PUBLISHED
    assert round_at(PUBLISHED) == ROUND
    assert round_at(PUBLISHED + 2.9) == ROUND
    assert round_at(rb.GENESIS - 1) == 0
    # A tick that loaded its orders exactly as a round came out uses the next one.
    assert round_after(PUBLISHED) == ROUND + 1
    assert round_after(PUBLISHED - 0.1) == ROUND


class _Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def time(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.now += s


def test_next_beacon_waits_for_the_round_and_falls_back_across_relays(monkeypatch):
    clock = _Clock(PUBLISHED - 1)
    monkeypatch.setattr(tb, "time", clock)
    asked = []

    def fetch(r, relay):
        asked.append((r, relay, clock.now))
        return Beacon(r, SIGNATURE) if relay == tb.RELAYS[1] else None

    monkeypatch.setattr(tb, "fetch", fetch)
    b = tb.next_beacon(PUBLISHED - 1)
    assert b.round == ROUND
    assert asked[0] == (ROUND, tb.RELAYS[0], PUBLISHED)  # slept until the round was out
    assert [a[1] for a in asked] == list(tb.RELAYS[:2])


def test_next_beacon_gives_up_after_the_wait(monkeypatch):
    monkeypatch.setattr(tb, "time", _Clock(PUBLISHED))
    monkeypatch.setattr(tb, "fetch", lambda r, relay: None)
    with pytest.raises(tb.BeaconUnavailable):
        tb.next_beacon(PUBLISHED)


def test_fetch_rejects_a_reply_that_does_not_check_out(monkeypatch):
    import io
    import json

    def reply(body):
        def urlopen(req, timeout):
            return io.BytesIO(json.dumps(body).encode())

        return urlopen

    good = {"round": ROUND, "signature": SIGNATURE.hex(), "randomness": RANDOMNESS}
    monkeypatch.setattr(tb.urllib.request, "urlopen", reply(good))
    assert tb.fetch(ROUND, "https://relay") == Beacon(ROUND, SIGNATURE)
    monkeypatch.setattr(tb.urllib.request, "urlopen", reply({**good, "randomness": "00" * 32}))
    assert tb.fetch(ROUND, "https://relay") is None
    monkeypatch.setattr(tb.urllib.request, "urlopen", reply({**good, "round": ROUND + 1}))
    assert tb.fetch(ROUND, "https://relay") is None


@pytest.mark.parametrize(
    "body",
    [
        [],
        None,
        {"round": ROUND},
        {"round": ROUND, "signature": "not hex", "randomness": RANDOMNESS},
        {"round": "x", "signature": SIGNATURE.hex(), "randomness": RANDOMNESS},
        {"round": ROUND, "signature": SIGNATURE.hex(), "randomness": 7},
    ],
)
def test_fetch_returns_none_for_a_malformed_reply(monkeypatch, body):
    import io
    import json

    monkeypatch.setattr(tb.urllib.request, "urlopen", lambda req, timeout: io.BytesIO(json.dumps(body).encode()))
    assert tb.fetch(ROUND, "https://relay") is None


@pytest.mark.parametrize(
    "error", [http.client.IncompleteRead(b""), ConnectionResetError(), UnicodeDecodeError("utf-8", b"", 0, 1, "x")]
)
def test_fetch_returns_none_when_reading_the_body_fails(monkeypatch, error):
    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, *a):
            raise error

    monkeypatch.setattr(tb.urllib.request, "urlopen", lambda req, timeout: Resp())
    assert tb.fetch(ROUND, "https://relay") is None


@pytest.mark.parametrize("relay", ["file:///etc/passwd", "ftp://relay", "data:,"])
def test_fetch_opens_only_http_and_https_relays(monkeypatch, relay):
    opened = []
    monkeypatch.setattr(tb.urllib.request, "urlopen", lambda *a, **k: opened.append(a))
    with pytest.raises(ValueError, match="non-http"):
        tb.fetch(ROUND, relay)
    assert not opened


def test_fetch_never_reads_an_unbounded_body(monkeypatch):
    import io
    import json

    reads = []
    good = json.dumps({"round": ROUND, "signature": SIGNATURE.hex(), "randomness": RANDOMNESS}).encode()

    class Resp(io.BytesIO):
        def read(self, size=-1):
            reads.append(size)
            return super().read(size)

    # A relay that answers with far more than any beacon reply needs, valid JSON at the front.
    huge = good + b" " * (4 << 20)
    monkeypatch.setattr(tb.urllib.request, "urlopen", lambda req, timeout: Resp(huge))
    assert tb.fetch(ROUND, "https://relay") is None
    assert reads and all(0 < size <= (1 << 20) + 1 for size in reads)


def test_the_proxy_tunnels_only_a_relay_on_443(monkeypatch):
    import threading

    from atlas_realms.tick import proxy

    opened = []

    def connect(addr, timeout):
        opened.append(addr)
        raise OSError("stopped")

    monkeypatch.setattr(proxy.socket, "create_connection", connect)
    server = proxy.Server(("127.0.0.1", 0), proxy.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        refused = _ask_proxy(port, b"CONNECT evil.example:443 HTTP/1.1\r\n\r\n")
        allowed = _ask_proxy(port, b"CONNECT api.drand.sh:443 HTTP/1.1\r\n\r\n")
    finally:
        server.shutdown()
        server.server_close()
    assert refused.startswith(b"HTTP/1.1 403")
    assert allowed.startswith(b"HTTP/1.1 502")
    assert opened == [("api.drand.sh", 443)]
    assert proxy.connect_target("CONNECT api.drand.sh:80 HTTP/1.1") is None
    assert proxy.connect_target("CONNECT 1.2.3.4:443 HTTP/1.1") is None


def _ask_proxy(port: int, request: bytes) -> bytes:
    import socket

    with socket.socket() as sock:
        sock.settimeout(2)
        sock.connect(("127.0.0.1", port))
        sock.sendall(request)
        return sock.recv(200)


@pytest.mark.parametrize("trickle", [b"HTTP/1.1 200 OK\r\nX-Slow: ", b"HTTP/1.1 200 OK\r\nContent-Length: 500\r\n\r\n"])
def test_a_relay_that_trickles_its_reply_is_dropped_for_the_next_one(monkeypatch, trickle):
    """Headers or body, a byte now and then: no single read times out, so only the total limit ends it."""
    import json
    import socket
    import threading
    import time

    good = json.dumps({"round": ROUND, "signature": SIGNATURE.hex(), "randomness": RANDOMNESS}).encode()
    done = threading.Event()

    def serve(server: socket.socket, slow: bool) -> None:
        conn, _ = server.accept()
        with conn:
            conn.recv(4096)
            if not slow:
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(good) + good)
                return
            conn.sendall(trickle)
            while not done.wait(0.05):
                try:
                    conn.sendall(b"x")
                except OSError:
                    return

    servers = [socket.create_server(("127.0.0.1", 0)) for _ in range(2)]
    for s, slow in zip(servers, (True, False), strict=True):
        threading.Thread(target=serve, args=(s, slow), daemon=True).start()
    monkeypatch.setattr(tb, "RELAYS", tuple(f"http://127.0.0.1:{s.getsockname()[1]}" for s in servers))
    monkeypatch.setattr(tb, "TIMEOUT", 0.3)
    monkeypatch.setattr(tb, "TOTAL", 0.5, raising=False)
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    started = time.monotonic()
    threading.Timer(5, done.set).start()  # ends the test on a tree without the limit
    try:
        assert tb.next_beacon(PUBLISHED - 1) == Beacon(ROUND, SIGNATURE)
        assert time.monotonic() - started < 4
    finally:
        done.set()
        for s in servers:
            s.close()
