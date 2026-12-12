"""scripts/sea_mask.py: the tile URLs it fetches come from a remote TileJSON, so only https is ever opened."""

import importlib
import sys
import types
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
    monkeypatch.setattr(sea_mask.urllib.request, "urlopen", lambda *a, **k: opened.append(a))
    monkeypatch.setattr(sea_mask, "CACHE", None)
    with pytest.raises(ValueError, match="non-https"):
        sea_mask.fetch(url)
    assert not opened
