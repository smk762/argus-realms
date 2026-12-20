"""The only public HTTPS a tick worker can open.

A worker holds the database password. A NetworkPolicy can name an address, not a
hostname, and one drand relay is a Cloudflare anycast name, so an address
allowlist would still reach the rest of that network. Workers may open TCP only
to this proxy. It accepts CONNECT to the relays in `tick.beacon.RELAYS` on port
443, and nothing else. The proxy process has no database password.
"""

import contextlib
import selectors
import socket
import urllib.parse
from socketserver import StreamRequestHandler, ThreadingTCPServer

from atlas_realms.tick.beacon import RELAYS

PORT = 8112
MAX_HEAD = 4096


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


def _tunnel(client: socket.socket, upstream: socket.socket) -> None:
    pair = {client: upstream, upstream: client}
    with selectors.DefaultSelector() as sel:
        sel.register(client, selectors.EVENT_READ)
        sel.register(upstream, selectors.EVENT_READ)
        while True:
            events = sel.select(timeout=60)
            if not events:
                return
            for key, _ in events:
                try:
                    data = key.fileobj.recv(65536)
                except OSError:
                    return
                if not data:
                    # EOF is a half-close: stop reading this side, keep relaying the other.
                    with contextlib.suppress(KeyError, ValueError):
                        sel.unregister(key.fileobj)
                    try:
                        pair[key.fileobj].shutdown(socket.SHUT_WR)
                    except OSError:
                        return
                    if not sel.get_map():
                        return
                    continue
                try:
                    pair[key.fileobj].sendall(data)
                except OSError:
                    return


class Server(ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def serve(host: str = "0.0.0.0", port: int = PORT) -> None:
    with Server((host, port), Handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    serve()
