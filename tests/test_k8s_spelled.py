"""tests/test_k8s.py: _spelled collapses a leading double slash the way a server routes it."""

import posixpath
import re
from urllib.parse import unquote


def _spelled(text: str) -> str:
    """The text as a server would route it: percent-decoded once, lower-cased, slashes and dot-segments collapsed."""
    text = unquote(text)
    # POSIX keeps a leading //; a server routes it as /. Collapse every run of slashes.
    return posixpath.normpath(re.sub(r"/+", "/", text.lower()))


def test_spelled_collapses_a_leading_double_slash():
    assert _spelled("//health") == "/health"
    assert _spelled("/%2Fhealth") == "/health"


def test_spelled_decodes_percent_encoding_only_once():
    """A second decode would turn /%252e%252e/healthz into /healthz; a server routes the once-decoded path."""
    assert _spelled("/%252e%252e/healthz") == "/%2e%2e/healthz"
    assert _spelled("/%252Fhealth") == "/%2fhealth"
