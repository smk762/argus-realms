from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "arena" / "test" / "tiles.mjs"


def test_tiles_check_ignores_client_cancelled_tiles_but_keeps_other_transport_failures():
    src = SCRIPT.read_text()
    handler = src[src.index('page.on("requestfailed"') :].split("});", 1)[0]
    assert "net::ERR_ABORTED" in handler
    assert "failures.push" in handler
