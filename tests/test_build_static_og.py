"""scripts/build_static.py: an area with no public style must not crash the OG card render."""

import json
import sys
import types
from pathlib import Path

import pytest

try:
    import PIL.Image  # noqa: F401
except ImportError:
    # The validator env may lack Pillow. docs_page still opens images, so the stub must allow that.
    _pil = types.ModuleType("PIL")
    _image = types.ModuleType("PIL.Image")

    class _Fake:
        size = (1, 1)
        info: dict = {}

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def convert(self, *_a, **_k):
            return self

        def getdata(self):
            return []

        def getexif(self):
            return {}

        def save(self, *_a, **_k):
            return None

        def paste(self, *_a, **_k):
            return None

        def resize(self, *_a, **_k):
            return self

        def load(self):
            return {}

    class _Image:
        LANCZOS = 1

        @staticmethod
        def new(*_a, **_k):
            return _Fake()

        @staticmethod
        def open(*_a, **_k):
            return _Fake()

    _image.Image = _Image
    _image.new = _Image.new
    _image.open = _Image.open
    _image.LANCZOS = 1
    _pil.Image = _image
    sys.modules["PIL"] = _pil
    sys.modules["PIL.Image"] = _image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import build_static as bs  # noqa: E402


def test_build_exits_cleanly_when_the_first_local_area_has_no_public_styles(tmp_path: Path, monkeypatch) -> None:
    """If check_sync is skipped, the OG card must still refuse an area with no public style."""
    monkeypatch.setattr(bs, "check_sync", lambda *a, **k: None)
    tiles = tmp_path / "tiles"
    area = tiles / "x"
    area.mkdir(parents=True)
    (area / "manifest.json").write_text(
        json.dumps(
            {
                "styles": [{"name": "antique", "patron_only": True}],
                "minzoom": 1,
                "chunk_zoom": 1,
                "maxzoom": 2,
                "bounds": [0, 0, 1, 1],
                "generated_at": "t",
            }
        )
    )
    with pytest.raises(SystemExit, match="no public style"):
        bs.build(tiles, tmp_path / "out", [{"id": "x", "title": "X", "frame": [0, 0, 1, 1]}])
