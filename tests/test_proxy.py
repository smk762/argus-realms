"""The tick CONNECT proxy: leftover bytes after the head, and a half-close that must not drop the other direction."""

import socket
import threading

from atlas_realms.tick import proxy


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
        assert b"200" in reply
        assert client.recv(16) == b"ok"
        client.close()
        for _ in range(20):
            if "data" in got:
                break
            threading.Event().wait(0.05)
        assert got.get("data") == b"HELLO"
    finally:
        server.shutdown()
        server.server_close()
