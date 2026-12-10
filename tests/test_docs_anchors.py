"""Heading ids on the docs page stay unique when a suffixed duplicate meets a heading that already ends in `-1`."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import atlas_docs as ad  # noqa: E402


def test_a_duplicate_heading_suffix_never_repeats_an_existing_id(tmp_path: Path, monkeypatch) -> None:
    doc = ad.Doc("doc", "docs/doc.md", "Doc")
    (tmp_path / "doc.md").write_text("# Doc\n\n## Foo\n\n## Foo\n\n## Foo 1\n")
    monkeypatch.setattr(ad, "DOCS", (doc,))
    record = {"atlas": {"commit": "a" * 40}, "files": {doc.path: {"as": "doc.md"}}}
    ids = re.findall(r' id="([^"]+)"', ad.render(record, tmp_path).html)
    assert len(ids) == len(set(ids)) == 4, ids
