"""The only public HTTPS a tick worker can open.

A worker holds the database password. A NetworkPolicy can name an address, not a
hostname, and one drand relay is a Cloudflare anycast name, so an address
allowlist would still reach the rest of that network. Workers may open TCP only
to this proxy. It accepts CONNECT to the relays in `tick.beacon.RELAYS` on port
443, and nothing else. The proxy process has no database password.
"""

import selectors
import socket
import time
import urllib.parse
from socketserver import StreamRequestHandler, ThreadingTCPServer

from atlas_realms.tick.beacon import RELAYS

PORT = 8112
MAX_HEAD = 4096
MAX_TUNNEL = 15.0  # seconds a tunnel may live, busy or not: one beacon request takes at most `tick.beacon.TOTAL`
MAX_PENDING = 256 * 1024  # bytes queued for one peer; a full buffer stops reading the other side


def relay_hosts() -> frozenset[str]:
    """Hostnames of `RELAYS`, each https with no explicit port other than 443."""
    hosts = []
    for relay in RELAYS:
        parts = urllib.parse.urlsplit(relay)
        host = parts.hostname
        if parts.scheme != "https" or parts.port not in (None, 443) or not host or host != host.lower():
            raise ValueError(f"relay is not https on 443: {relay}")
        hosts.append(host)
    return frozenset(hosts)


def connect_target(line: str) -> tuple[str, int] | None:
    """Host and port of one CONNECT request, or None when the proxy must refuse it."""
    parts = line.strip().split(" ")
    if len(parts) != 3 or parts[0] != "CONNECT" or not parts[2].startswith("HTTP/1."):
        return None
    hostport = parts[1]
    # An IPv6 literal, userinfo, or a second colon is not a relay hostname.
    if hostport.startswith("[") or "@" in hostport or hostport.count(":") != 1:
        return None
    host, _, port_s = hostport.partition(":")
    if host not in relay_hosts() or port_s != "443":
        return None
    return host, 443


class Handler(StreamRequestHandler):
    def handle(self) -> None:
        self.request.settimeout(10)
        try:
            data = self._read_head()
            line = data.split(b"\r\n", 1)[0].decode("ascii")
        except (TimeoutError, OSError, UnicodeError):
            return
        target = connect_target(line) if b"\r\n" in data else None
        if target is None:
            self._send(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return
        try:
            upstream = socket.create_connection(target, timeout=10)
        except OSError:
            self._send(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return
        self._send(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        rest = data.split(b"\r\n\r\n", 1)[1] if b"\r\n\r\n" in data else b""
        with upstream:
            if rest:
                try:
                    upstream.sendall(rest)
                except OSError:
                    return
            _tunnel(self.request, upstream)

    def _read_head(self) -> bytes:
        data = b""
        while b"\r\n\r\n" not in data and len(data) < MAX_HEAD:
            chunk = self.request.recv(MAX_HEAD - len(data))
            if not chunk:
                break
            data += chunk
        return data

    def _send(self, data: bytes) -> None:
        try:
            self.request.sendall(data)
        except OSError:
            return


def _interest(
    sel: selectors.BaseSelector,
    sock: socket.socket,
    events: int,
    current: dict[socket.socket, int],
) -> None:
    previous = current.get(sock)
    if previous == events:
        return
    if not events:
        if previous is not None:
            sel.unregister(sock)
            del current[sock]
        return
    if previous is None:
        sel.register(sock, events)
    else:
        sel.modify(sock, events)
    current[sock] = events


def _tunnel(client: socket.socket, upstream: socket.socket) -> None:
    # A blocking sendall in this single thread stalls the reverse read. When both
    # peers write at once, each kernel buffer fills and the tunnel deadlocks inside
    # sendall, so the select timeout never fires. Buffer each direction and register
    # EVENT_WRITE only while that buffer still has bytes.
    pair = {client: upstream, upstream: client}
    pending: dict[socket.socket, bytearray] = {client: bytearray(), upstream: bytearray()}
    closed: set[socket.socket] = set()
    shut: set[socket.socket] = set()
    interest: dict[socket.socket, int] = {}
    for sock in pair:
        sock.setblocking(False)

    def watch(sock: socket.socket) -> None:
        events = selectors.EVENT_WRITE if pending[sock] else 0
        if sock not in closed and len(pending[pair[sock]]) < MAX_PENDING:
            events |= selectors.EVENT_READ
        _interest(sel, sock, events, interest)

    def half_close(sock: socket.socket) -> bool:
        """Propagate a peer's EOF once its bytes are flushed. False if the socket is already gone."""
        if pair[sock] not in closed or pending[sock] or sock in shut:
            return True
        try:
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            return False
        shut.add(sock)
        return True

    deadline = time.monotonic() + MAX_TUNNEL
    with selectors.DefaultSelector() as sel:
        for sock in pair:
            watch(sock)
        while True:
            # A single EOF is a half-close: keep relaying the other direction until it ends too.
            if len(closed) == len(pair) and not any(pending.values()):
                return
            left = deadline - time.monotonic()
            if left <= 0:  # a peer that keeps sending a byte now and then is never idle
                return
            try:
                events = sel.select(timeout=left)
            except OSError:
                return
            if not events:
                return
            for key, mask in events:
                sock = key.fileobj
                if mask & selectors.EVENT_READ and sock not in closed:
                    try:
                        data = sock.recv(65536)
                    except BlockingIOError:
                        data = None
                    except OSError:
                        return
                    if data == b"":
                        # EOF is a half-close: stop reading this side, keep relaying the other.
                        closed.add(sock)
                        watch(sock)
                        if not half_close(pair[sock]):
                            return
                    elif data:
                        dest = pair[sock]
                        pending[dest].extend(data)
                        watch(dest)
                        watch(sock)
                if mask & selectors.EVENT_WRITE and pending[sock]:
                    try:
                        sent = sock.send(pending[sock])
                    except BlockingIOError:
                        continue
                    except OSError:
                        return
                    if not sent:
                        return
                    del pending[sock][:sent]
                    watch(sock)
                    watch(pair[sock])
                    if not half_close(sock):
                        return


class Server(ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def serve(host: str = "0.0.0.0", port: int = PORT) -> None:
    with Server((host, port), Handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    serve()
