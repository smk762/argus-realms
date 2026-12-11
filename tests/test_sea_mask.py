"""scripts/sea_mask.py: a tile fetch stays on https, including through redirects."""

import http.client
import ssl
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

# sea_mask imports the raster stack at import time. The fetch check does not use it, and the stubs must not
# leak into the rest of the suite.
_STUBS = ("numpy", "PIL", "PIL.Image", "PIL.ImageDraw", "scipy", "scipy.ndimage", "mapbox_vector_tile", "sea_mask")


def _install_stubs() -> dict[str, types.ModuleType | None]:
    saved = {name: sys.modules.get(name) for name in _STUBS}

    def stub(name: str, **attrs: object) -> types.ModuleType:
        mod = types.ModuleType(name)
        mod.__path__ = []
        for key, value in attrs.items():
            setattr(mod, key, value)
        sys.modules[name] = mod
        return mod

    stub("numpy", ndarray=object, uint8=0)
    pil = stub("PIL")
    stub("PIL.Image")
    stub("PIL.ImageDraw")
    pil.Image = sys.modules["PIL.Image"]
    pil.ImageDraw = sys.modules["PIL.ImageDraw"]
    scipy = stub("scipy")
    scipy.ndimage = stub("scipy.ndimage")
    stub("mapbox_vector_tile")
    return saved


def _restore_stubs(saved: dict[str, types.ModuleType | None]) -> None:
    for name, prev in saved.items():
        if prev is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = prev


def _serve(handler: type[BaseHTTPRequestHandler]) -> tuple[ThreadingHTTPServer, int]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, port


def test_an_https_tile_url_that_redirects_off_https_is_refused(tmp_path, monkeypatch):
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
    import subprocess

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
    saved = _install_stubs()
    import sea_mask

    try:
        with pytest.raises(ValueError, match="non-https"):
            sea_mask._fetch(f"https://127.0.0.1:{port}/tile")
    finally:
        _restore_stubs(saved)
        bounce.shutdown()
        clear_httpd.shutdown()
    assert "hit" not in clear
