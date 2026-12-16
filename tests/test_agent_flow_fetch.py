"""The agent-pack fetch refuses a base that is not this audit host over https."""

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
