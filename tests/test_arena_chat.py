"""The arena chat's static guards (issue #59): the vendored agent runtime is exactly its pin, and the CSP opens only
what the chat needs: its LLM providers in connect-src and the runtime's one <style> by hash, never 'unsafe-inline'.
The chat's behaviour is tested in arena/test/chat.test.mjs (CI `arena`)."""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "arena"))
sys.path.insert(0, str(ROOT / "arena" / "scripts"))

import build  # noqa: E402
import vendor_agentify  # noqa: E402


def _csp() -> dict[str, list[str]]:
    line = next(x for x in build.headers().splitlines() if "Content-Security-Policy" in x)
    return {d.split()[0]: d.split()[1:] for d in line.split(": ", 1)[1].split("; ")}


def test_design_names_where_the_chat_key_is_stored():
    text = (ROOT / "arena" / "DESIGN.md").read_text()
    assert "nsweb-byok-profiles-v1" in text
    assert "localStorage" in text
    assert "any script on the origin can read the key" in text


def test_design_documents_solo_seed_visibility_and_llm_output_rendering():
    text = (ROOT / "arena" / "DESIGN.md").read_text()
    assert "solo outcomes are not" in text and "replayable by design" in text


def test_the_vendored_runtime_is_its_pin():
    assert vendor_agentify.problems() == []
    pin = json.loads(vendor_agentify.PIN.read_text())
    assert re.fullmatch(r"[0-9a-f]{40}", pin["commit"])
    assert "runtime/generated/agent-runner.bundle.js" not in pin["files"]


def test_an_edited_extra_or_missing_vendored_file_is_caught(tmp_path, monkeypatch):
    import shutil

    copy = tmp_path / "agentify-website"
    shutil.copytree(vendor_agentify.VENDOR, copy)
    monkeypatch.setattr(vendor_agentify, "VENDOR", copy)
    monkeypatch.setattr(vendor_agentify, "PIN", copy / "pin.json")
    assert vendor_agentify.problems() == []
    (copy / "runtime" / "llm.js").write_text("// edited\n", encoding="utf-8")
    (copy / "runtime" / "extra.js").write_text("", encoding="utf-8")
    (copy / "runtime" / "kernel.js").unlink()
    bad = vendor_agentify.problems()
    assert any(b.startswith("edited: runtime/llm.js") for b in bad)
    assert "not in the pin: runtime/extra.js" in bad
    assert "missing: runtime/kernel.js" in bad


def test_the_csp_adds_only_the_llm_providers_and_the_runtime_style_hash():
    csp = _csp()
    assert csp["connect-src"] == ["'self'", build.BASEMAP, *build.LLM_PROVIDERS]
    assert all(p.startswith("https://") for p in build.LLM_PROVIDERS)
    styles = csp["style-src"]
    assert "'unsafe-inline'" not in styles and "'unsafe-hashes'" not in styles
    assert [s for s in styles if s.startswith("'sha256-")] == [build.runtime_style_hash()]
    # No third-party script came with the chat: any script on this origin could read the player's key.
    assert csp["script-src"] == ["'self'", build.BEACON, "'wasm-unsafe-eval'", f"{build.MAPLIBRE}.js"]
    assert csp["frame-ancestors"] == ["'none'"]


def test_the_style_hash_refuses_a_template_it_cannot_hash():
    import pytest

    assert build._js_template("x = `a{b}`;", "x = `") == "a{b}"
    for bad in ("x = `a${b}`;", "x = `a\\nb`;", "y = `a`;"):
        with pytest.raises(SystemExit):
            build._js_template(bad, "x = `")
