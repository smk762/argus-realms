"""scripts/atlas_docs.py: uvx is waited on with a timeout. Isolated so collection does not need Pillow."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import atlas_docs as ad  # noqa: E402


def test_atlas_version_waits_on_uvx_with_a_timeout(monkeypatch, tmp_path: Path) -> None:
    seen: list[dict] = []

    def run(cmd, **kw):
        seen.append(kw)

        class Result:
            returncode = 0
            stdout: str | bytes = b""

        out = Result()
        if isinstance(cmd, list) and cmd[:1] == ["uvx"]:
            if "timeout" not in kw:
                raise AssertionError("uvx waits forever")
            out.stdout = "0.3.1"
        return out

    monkeypatch.setattr(ad.subprocess, "run", run)
    assert ad.atlas_version(tmp_path, "abc") == "0.3.1"
    assert any(kw.get("timeout") == ad.UVX_TIMEOUT for kw in seen)
