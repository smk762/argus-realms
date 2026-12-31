import json
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "arena" / "test" / "tiles.mjs"
NODE = shutil.which("node")


def _requestfailed_handler(src: str) -> str:
    """Extract the callback while respecting nested JavaScript braces."""
    start = src.index('page.on("requestfailed"')
    callback = src.index("(r) =>", start)
    opening = src.index("{", callback)
    depth = 0
    quote = None
    escaped = False
    for pos in range(opening, len(src)):
        char = src[pos]
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in "'\"`":
            quote = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return src[callback : pos + 1]
    raise AssertionError("requestfailed handler has unbalanced braces")


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_tiles_check_ignores_client_cancelled_tiles_but_keeps_other_transport_failures():
    handler = _requestfailed_handler(SCRIPT.read_text())
    script = (
        """
const TILE = /\\/tiles\\/([a-z-]+)\\/[a-z]+\\/\\d+\\/\\d+\\/\\d+\\.webp$/;
const failures = [];
const handler = """
        + handler
        + """;
const request = (errorText) => ({
  url: () => "https://example.test/tiles/region/foo/1/2/3.webp",
  failure: () => ({ errorText }),
});
handler(request("net::ERR_ABORTED"));
handler(request("net::ERR_CONNECTION_RESET"));
console.log(JSON.stringify(failures));
"""
    )
    result = subprocess.run([NODE, "--input-type=module", "-e", script], check=True, capture_output=True, text=True)
    assert json.loads(result.stdout) == [
        ["https://example.test/tiles/region/foo/1/2/3.webp", "net::ERR_CONNECTION_RESET"]
    ]
