"""scripts/atlas_docs.py reads the imported docs as UTF-8, whatever the machine's locale is."""

import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import atlas_docs  # noqa: E402


def test_the_record_check_reads_the_docs_the_same_under_an_ascii_locale():
    env = {**os.environ, "LC_ALL": "POSIX", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
    script = "import sys; sys.path.insert(0, 'scripts'); import atlas_docs; atlas_docs.load_record()"
    got = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr


def test_the_record_check_reads_each_doc_once(monkeypatch):
    """The text the opsec gate reads must be the bytes that were hashed, not a second read of the file."""
    reads, real = Counter(), Path.read_bytes

    def counted(path: Path) -> bytes:
        reads[path] += 1
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", counted)
    record = atlas_docs.load_record()
    assert reads == {atlas_docs.VENDOR / e["as"]: 1 for e in record["files"].values()}
