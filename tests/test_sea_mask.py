"""scripts/sea_mask.py: the tile URLs it fetches come from a remote TileJSON, so only https is ever opened, through redirects too."""

import http.client
import importlib
import ssl
import subprocess
import sys
import threading
import types
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


@pytest.fixture
def sea_mask(monkeypatch):
    # Its rasterising dependencies (inline script metadata) aren't in the dev install, and fetching needs none of them.
    for name in ("mapbox_vector_tile", "scipy", "scipy.ndimage"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    sys.modules["scipy"].ndimage = sys.modules["scipy.ndimage"]
    monkeypatch.syspath_prepend(str(SCRIPTS))
    monkeypatch.delitem(sys.modules, "sea_mask", raising=False)
    return importlib.import_module("sea_mask")


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/0/0/0.pbf", "http://example.com/0/0/0.pbf"])
def test_fetch_refuses_a_non_https_url(sea_mask, monkeypatch, url):
    # Calls fetch() directly; the TileJSON-to-fetch wiring in main() is not exercised here.
    opened = []
    monkeypatch.setattr(sea_mask, "_open", lambda *a, **k: opened.append(a))
    monkeypatch.setattr(sea_mask, "CACHE", None)
    with pytest.raises(ValueError, match="non-https"):
        sea_mask.fetch(url)
    assert not opened


def test_a_tile_response_over_the_cap_is_refused(sea_mask, monkeypatch):
    """A body that fills the capped read is refused; a short body is returned whole.

    The oversized reply is whatever read(n) was asked for, so this does not depend on the cap's name or
    value: an uncapped r.read() just returns the body and does not raise.
    """
    monkeypatch.setattr(sea_mask, "CACHE", None)
    monkeypatch.setattr(sea_mask.time, "sleep", lambda *_a, **_k: None)
    calls: list[int] = []

    class Body:
        def __init__(self, payload: bytes | None = None):
            self.payload = payload
            self.pos = 0

        def read(self, n: int = -1) -> bytes:
            calls.append(n)
            if self.payload is None:
                # No size, or a negative one, is an unbounded read: hand back a modest body the old code keeps.
                if n is None or n < 0:
                    return b"uncapped-body"
                return b"x" * n
            if n is None or n < 0:
                n = len(self.payload) - self.pos
            chunk = self.payload[self.pos : self.pos + n]
            self.pos += len(chunk)
            return chunk

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    bodies = [Body()]

    def urlopen(req, timeout=30):
        return bodies.pop(0)

    monkeypatch.setattr(sea_mask, "_open", urlopen)
    url = "https://tiles.example/planet/0/0/0.pbf"
    with pytest.raises(ValueError, match="exceeds"):
        sea_mask.fetch(url)
    # The cap has to be applied on the read itself, not after the whole body is already in memory.
    assert calls and isinstance(calls[0], int) and calls[0] >= 0

    bodies.append(Body(b"ok-tile"))
    assert sea_mask.fetch(url) == b"ok-tile"


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://tiles.example/0/0/0.pbf", code, "no", None, None)


@pytest.mark.parametrize("code", [400, 403, 404, 410])
def test_permanent_http_errors_are_not_retried(sea_mask, monkeypatch, code):
    calls = []

    def urlopen(*_a, **_k):
        calls.append(1)
        raise _http_error(code)

    monkeypatch.setattr(sea_mask, "_open", urlopen)
    sleeps = []
    monkeypatch.setattr(sea_mask.time, "sleep", lambda seconds: sleeps.append(seconds))
    with pytest.raises(urllib.error.HTTPError) as raised:
        sea_mask._fetch("https://tiles.example/0/0/0.pbf")
    assert raised.value.code == code
    assert calls == [1]
    assert sleeps == []


@pytest.mark.parametrize("code", [408, 429, 500, 503])
def test_transient_http_errors_are_retried(sea_mask, monkeypatch, code):
    calls = []

    def urlopen(*_a, **_k):
        calls.append(1)
        raise _http_error(code)

    monkeypatch.setattr(sea_mask, "_open", urlopen)
    sleeps = []
    monkeypatch.setattr(sea_mask.time, "sleep", lambda seconds: sleeps.append(seconds))
    with pytest.raises(urllib.error.HTTPError) as raised:
        sea_mask._fetch("https://tiles.example/0/0/0.pbf")
    assert raised.value.code == code
    assert len(calls) == 4
    assert sleeps == [1, 2, 4]


def _serve(handler: type[BaseHTTPRequestHandler]) -> tuple[ThreadingHTTPServer, int]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, port


def test_an_https_tile_url_that_redirects_off_https_is_refused(sea_mask, tmp_path, monkeypatch):
    clear = {}

    class Clear(BaseHTTPRequestHandler):
        def do_GET(self):
            clear["hit"] = True
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"cleartext")

        def log_message(self, *_args):
            return

    clear_httpd, clear_port = _serve(Clear)
    location = f"http://127.0.0.1:{clear_port}/tile"

    class Bounce(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", location)
            self.end_headers()

        def log_message(self, *_args):
            return

    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-nodes",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    bounce = ThreadingHTTPServer(("127.0.0.1", 0), Bounce)
    bounce.socket = ctx.wrap_socket(bounce.socket, server_side=True)
    port = bounce.server_address[1]
    threading.Thread(target=bounce.serve_forever, daemon=True).start()

    def trusted(_version):
        client = ssl.create_default_context()
        client.load_verify_locations(cert)
        return client

    monkeypatch.setattr(http.client, "_create_https_context", trusted)
    try:
        with pytest.raises(ValueError, match="non-https"):
            sea_mask._fetch(f"https://127.0.0.1:{port}/tile")
    finally:
        bounce.shutdown()
        clear_httpd.shutdown()
    assert "hit" not in clear


@pytest.mark.parametrize("cuts", [1, 4])
def test_a_tile_cut_off_part_way_is_retried_and_never_cached(sea_mask, monkeypatch, tmp_path, cuts):
    """A body shorter than its Content-Length is a failed download, not a tile."""
    asked = []

    class Cut(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(1)
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(b"x" * (300 if len(asked) <= cuts else 1000))

        def log_message(self, *_args):
            return

    httpd, port = _serve(Cut)
    monkeypatch.setattr(sea_mask, "_open", lambda *_a, **_k: urllib.request.urlopen(f"http://127.0.0.1:{port}/"))
    monkeypatch.setattr(sea_mask, "CACHE", tmp_path)
    monkeypatch.setattr(sea_mask.time, "sleep", lambda _seconds: None)
    url = "https://tiles.example/planet/0/0/0.pbf"
    try:
        if cuts == 1:
            assert len(sea_mask.fetch(url)) == 1000
            assert [p.stat().st_size for p in tmp_path.rglob("*") if p.is_file()] == [1000]
        else:
            with pytest.raises(http.client.IncompleteRead):
                sea_mask.fetch(url)
            assert not [p for p in tmp_path.rglob("*") if p.is_file()]
    finally:
        httpd.shutdown()
        httpd.server_close()
