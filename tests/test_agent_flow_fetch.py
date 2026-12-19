"""The agent-pack fetch refuses a base that is not this audit host over https."""

import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = (".cursor/rules/agent-coding-packs.mdc", "AGENTS.md")


def test_the_agent_flow_fetch_pins_https_and_the_audit_host() -> None:
    for name in FILES:
        text = (ROOT / name).read_text()
        assert "https://audit.smk.dog" in text, name
        assert "--proto '=https'" in text, name
        assert "--proto-redir '=https'" in text, name
        assert 'curl -fsS "$AI_AUDIT_PUBLIC_BASE_URL/audit/agent-flow?repo=argus-realms"' not in text, name


BYPASSES = (
    "https://audit.smk.dog.attacker.example",
    "https://audit.smk.dogfood.example",
    "https://audit.smk.dog@attacker.example",
    "https://audit.smk.dog:8443@attacker.example",
    "https://audit.smk.dog/x/../@attacker.example",
    "http://audit.smk.dog",
    "",
)


def _fetch_command(text: str) -> str:
    start = text.index('`case "$AI_AUDIT_PUBLIC_BASE_URL"') + 1
    return text[start : text.index("`", start)]


def _run(command: str, base: str, tmp_path: Path) -> tuple[int, bool]:
    called = tmp_path / "called"
    called.unlink(missing_ok=True)
    fake = tmp_path / "bin" / "curl"
    fake.parent.mkdir(exist_ok=True)
    fake.write_text(f'#!/bin/sh\ntouch "{called}"\n')
    fake.chmod(0o755)
    env = {"PATH": f"{fake.parent}:{os.environ['PATH']}", "AI_AUDIT_PUBLIC_BASE_URL": base}
    proc = subprocess.run([shutil.which("sh") or "/bin/sh", "-c", command], env=env, capture_output=True)
    return proc.returncode, called.exists()


def test_the_agent_flow_fetch_refuses_a_lookalike_host(tmp_path: Path) -> None:
    for name in FILES:
        command = _fetch_command((ROOT / name).read_text())
        assert _run(command, "https://audit.smk.dog", tmp_path) == (0, True), name
        for base in BYPASSES:
            code, fetched = _run(command, base, tmp_path)
            assert code != 0 and not fetched, (name, base)
