"""What a player is told about an order's result: "ok: ..." did what was asked, with something to say about it."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from .test_site_app import function_source

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
RESULTS = ["ok", "ok: contract broken", "ok: repaired 3 of 10 HP", "not enough coins"]

pytestmark = pytest.mark.skipif(NODE is None, reason="needs node")


def node(script: str) -> list:
    r = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.parametrize("page", ["web/app.js", "arena/src/app.js"])
def test_the_panel_calls_only_a_refusal_refused(page: str) -> None:
    report = function_source((ROOT / page).read_text(), "function reportResult(r)")
    said = node(
        f"const said = []; const toast = (t) => said.push(t);\n{report}\n"
        f"{json.dumps(RESULTS)}.forEach((r) => reportResult(r)); console.log(JSON.stringify(said));"
    )
    assert said == ["Done: contract broken", "Done: repaired 3 of 10 HP", "Order refused: not enough coins"]


def test_the_chat_calls_only_a_refusal_failed() -> None:
    submit = function_source((ROOT / "arena/src/chat/actions.js").read_text(), "async function submit(kind, payload)")
    oks = node(
        f"const RESULT_WAIT_MS = 1000, POLL_MS = 1, results = {json.dumps(RESULTS)};\n"
        "const page = () => ({ order: async (k) => ({ ok: true, id: k }), read: async () => ({ results }) });\n"
        f"{submit}\n"
        "const out = []; for (const i of results.keys()) out.push((await submit(i, {})).ok);\n"
        "console.log(JSON.stringify(out));"
    )
    assert oks == [True, True, True, False]
