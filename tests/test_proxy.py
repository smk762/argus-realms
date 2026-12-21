"""CONNECT proxy: leftover bytes, a half-close that keeps the other direction, and full-duplex that must not deadlock."""

import select
import socket
import threading
import time

from atlas_realms.tick import proxy

_BUF = 4096


def _shrink(sock: socket.socket) -> None:
    for opt in (socket.SO_SNDBUF, socket.SO_RCVBUF):
        sock.setsockopt(socket.SOL_SOCKET, opt, _BUF)


def _room(sock: socket.socket) -> int:
    return sock.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF) + sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)


def _push_then_pull(
    sock: socket.socket,
    outgoing: bytes,
    incoming_len: int,
    deadline: float,
    results: dict[str, object],
    name: str,
) -> None:
    """Send the whole payload before reading, so a stalled relay cannot be drained."""
    try:
        sent = 0
        while sent < len(outgoing):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                results[name] = TimeoutError(f"send stalled at {sent}/{len(outgoing)}")
                return
            _readable, writable, _errors = select.select([], [sock], [], remaining)
            if not writable:
                results[name] = TimeoutError(f"send stalled at {sent}/{len(outgoing)}")
                return
            try:
                sent += sock.send(outgoing[sent:])
            except BlockingIOError:
                continue
        got = bytearray()
        while len(got) < incoming_len:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                results[name] = TimeoutError(f"recv stalled at {len(got)}/{incoming_len}")
                return
            readable, _writable, _errors = select.select([sock], [], [], remaining)
            if not readable:
                results[name] = TimeoutError(f"recv stalled at {len(got)}/{incoming_len}")
                return
            try:
                chunk = sock.recv(65536)
            except BlockingIOError:
                continue
            if not chunk:
                results[name] = ConnectionError(f"closed after {len(got)}/{incoming_len}")
                return
            got.extend(chunk)
        results[name] = bytes(got)
    except Exception as exc:
        results[name] = exc


def test_a_half_close_still_relays_the_other_direction():
    client, client_end = socket.socketpair()
    upstream_end, upstream = socket.socketpair()
    thread = threading.Thread(target=proxy._tunnel, args=(client_end, upstream_end), daemon=True)
    thread.start()
    try:
        client.sendall(b"ping")
        client.shutdown(socket.SHUT_WR)
        upstream.settimeout(2)
        assert upstream.recv(16) == b"ping"
        upstream.sendall(b"pong")
        client.settimeout(2)
        assert client.recv(16) == b"pong"
        upstream.shutdown(socket.SHUT_WR)
        thread.join(2)
        assert not thread.is_alive()
    finally:
        client.close()
        client_end.close()
        upstream.close()
        upstream_end.close()


def _split_connect_reply(reply: bytes, recv, payload_len: int) -> tuple[bytes, bytes]:
    """Head and tunneled payload. The read that finds the head may already hold payload bytes."""
    head, sep, body = reply.partition(b"\r\n\r\n")
    if sep != b"\r\n\r\n":
        return reply, b""
    payload = body
    while len(payload) < payload_len:
        chunk = recv(16)
        if not chunk:
            break
        payload += chunk
    return head, payload


def test_bytes_after_the_connect_head_are_forwarded(monkeypatch):
    got: dict = {}
    ready = threading.Event()

    def serve_upstream() -> None:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        got["port"] = sock.getsockname()[1]
        ready.set()
        conn, _ = sock.accept()
        conn.settimeout(2)
        try:
            got["data"] = conn.recv(64)
            conn.sendall(b"ok")
        finally:
            conn.close()
            sock.close()

    threading.Thread(target=serve_upstream, daemon=True).start()
    assert ready.wait(2)
    real_connect = socket.create_connection
    monkeypatch.setattr(
        proxy.socket,
        "create_connection",
        lambda target, timeout: real_connect(("127.0.0.1", got["port"]), timeout=timeout),
    )
    server = proxy.Server(("127.0.0.1", 0), proxy.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        client = real_connect((host, port), timeout=2)
        client.sendall(b"CONNECT api.drand.sh:443 HTTP/1.1\r\n\r\nHELLO")
        client.settimeout(2)
        reply = b""
        while b"\r\n\r\n" not in reply:
            chunk = client.recv(64)
            if not chunk:
                break
            reply += chunk
        head, payload = _split_connect_reply(reply, client.recv, len(b"ok"))
        assert b"200" in head
        assert payload == b"ok"
        client.close()
        for _ in range(20):
            if "data" in got:
                break
            threading.Event().wait(0.05)
        assert got.get("data") == b"HELLO"
    finally:
        server.shutdown()
        server.server_close()


def test_reply_reader_keeps_payload_bytes_that_arrived_with_the_connect_head():
    """A recv that completes the CONNECT head may already hold some or all of the tunneled payload.

    Asserting a fresh recv for that payload times out or sees the close when those bytes were already consumed.
    """
    head = b"HTTP/1.1 200 Connection Established\r\n\r\n"

    def refuse(_n: int) -> bytes:
        raise AssertionError("payload already arrived with the head")

    got_head, payload = _split_connect_reply(head + b"ok", refuse, len(b"ok"))
    assert b"200" in got_head
    assert payload == b"ok"

    rest = iter([b"k"])
    _, payload = _split_connect_reply(head + b"o", lambda _n: next(rest), len(b"ok"))
    assert payload == b"ok"

    rest = iter([b"ok"])
    _, payload = _split_connect_reply(head, lambda _n: next(rest), len(b"ok"))
    assert payload == b"ok"


def test_full_duplex_connect_does_not_deadlock_the_relay(monkeypatch):
    peer, upstream = socket.socketpair()
    _shrink(peer)
    _shrink(upstream)
    # The relay owns `upstream`; this end is only the test's, so non-blocking is safe.
    peer.setblocking(False)
    measured: list[int] = []

    def connect(addr, timeout):
        _shrink(upstream)
        return upstream

    monkeypatch.setattr(proxy.socket, "create_connection", connect)

    class Handler(proxy.Handler):
        def handle(self) -> None:
            _shrink(self.request)
            measured.append(_room(self.request))
            super().handle()

    server = proxy.Server(("127.0.0.1", 0), Handler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    client = socket.socket()
    _shrink(client)
    try:
        client.settimeout(5)
        client.connect(("127.0.0.1", server.server_address[1]))
        client.sendall(b"CONNECT api.drand.sh:443 HTTP/1.1\r\n\r\n")
        # The relay sets this socket non-blocking as it enters the tunnel, which
        # can race this read. select + BlockingIOError works in either mode.
        head = b""
        handshake_deadline = time.monotonic() + 5
        while b"\r\n\r\n" not in head:
            remaining = handshake_deadline - time.monotonic()
            assert remaining > 0, head
            readable, _writable, _errors = select.select([client], [], [], remaining)
            assert readable, head
            try:
                chunk = client.recv(256)
            except BlockingIOError:
                continue
            assert chunk, head
            head += chunk
        assert head.startswith(b"HTTP/1.1 200"), head
        # Bigger than every kernel buffer on the path. A blocking sendall in the
        # relay cannot finish unless the opposite peer is already reading.
        payload_len = measured[0] + _room(client) + _room(peer) + _room(upstream) + 65536
        to_upstream = b"d" * payload_len
        to_client = b"u" * payload_len
        results: dict[str, object] = {}
        deadline = time.monotonic() + 5
        threads = [
            threading.Thread(
                target=_push_then_pull,
                args=(client, to_upstream, len(to_client), deadline, results, "client"),
                daemon=True,
            ),
            threading.Thread(
                target=_push_then_pull,
                args=(peer, to_client, len(to_upstream), deadline, results, "upstream"),
                daemon=True,
            ),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=8)
        assert results.get("client") == to_client, results
        assert results.get("upstream") == to_upstream, results
    finally:
        client.close()
        peer.close()
        upstream.close()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)


def test_a_slow_reader_does_not_let_the_tunnel_buffer_grow_without_bound():
    """A peer that stops reading must apply backpressure instead of filling an unbounded bytearray."""
    client, client_end = socket.socketpair()
    upstream_end, upstream = socket.socketpair()
    for sock in (client, client_end, upstream_end, upstream):
        _shrink(sock)
        sock.setblocking(False)
    thread = threading.Thread(target=proxy._tunnel, args=(client_end, upstream_end), daemon=True)
    thread.start()
    payload = b"x" * (2 * 1024 * 1024)
    sent = 0
    deadline = time.monotonic() + 1.0
    try:
        while sent < len(payload) and time.monotonic() < deadline:
            try:
                n = client.send(payload[sent : sent + 65536])
            except BlockingIOError:
                time.sleep(0.01)
                continue
            if not n:
                break
            sent += n
        cap = getattr(proxy, "MAX_PENDING", 256 * 1024)
        room = _room(client) + _room(client_end) + _room(upstream_end) + _room(upstream) + cap
        assert sent < len(payload), sent
        assert sent <= room, (sent, room)
        got = bytearray()
        drain_until = time.monotonic() + 2
        while len(got) < sent and time.monotonic() < drain_until:
            try:
                chunk = upstream.recv(65536)
            except BlockingIOError:
                time.sleep(0.01)
                continue
            if not chunk:
                break
            got.extend(chunk)
        assert bytes(got) == payload[: len(got)]
        assert len(got) > 0
    finally:
        client.close()
        client_end.close()
        upstream.close()
        upstream_end.close()
        thread.join(2)


def test_a_tunnel_that_is_never_idle_still_ends(monkeypatch):
    """The peer sends a byte now and then, so an idle timer would start again each time."""
    monkeypatch.setattr(proxy, "MAX_TUNNEL", 0.3, raising=False)
    client, client_end = socket.socketpair()
    upstream_end, upstream = socket.socketpair()
    with client, client_end, upstream_end, upstream:
        thread = threading.Thread(target=proxy._tunnel, args=(client_end, upstream_end), daemon=True)
        thread.start()
        deadline = time.monotonic() + 2
        while thread.is_alive() and time.monotonic() < deadline:
            upstream.send(b"x")
            thread.join(0.05)
        assert not thread.is_alive()
