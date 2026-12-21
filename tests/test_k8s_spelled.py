"""tests/test_k8s.py: _spelled collapses a leading double slash the way a server routes it."""

import posixpath
import re
from urllib.parse import unquote


def _spelled(text: str) -> str:
    """The text as a server would route it: percent-decoded to a fixed point, lower-cased, slashes and dot-segments
    collapsed."""
    while (decoded := unquote(text)) != text:
        text = decoded
    # POSIX keeps a leading //; a server routes it as /. Collapse every run of slashes.
    return posixpath.normpath(re.sub(r"/+", "/", text.lower()))


def test_spelled_collapses_a_leading_double_slash():
    assert _spelled("//health") == "/health"
    assert _spelled("/%2Fhealth") == "/health"
