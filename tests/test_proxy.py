"""The CONNECT relay must keep moving bytes when both peers write at once."""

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
