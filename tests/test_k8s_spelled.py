"""tests/test_k8s.py: _spelled collapses a leading double slash the way a server routes it."""

from pathlib import Path

# Load only _spelled: importing test_k8s pulls yaml and the cluster helpers.
_SRC = Path(__file__).with_name("test_k8s.py").read_text()
_START = _SRC.index("def _spelled")
_END = _SRC.index("\ndef test_the_liveness_check_catches_health_by_any_probe")
_NS: dict = {}
exec("from urllib.parse import unquote\nimport posixpath\nimport re\n" + _SRC[_START:_END], _NS)  # noqa: S102
_spelled = _NS["_spelled"]


def test_spelled_collapses_a_leading_double_slash():
    assert _spelled("//health") == "/health"
    assert _spelled("/%2Fhealth") == "/health"
