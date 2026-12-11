"""AGENTS.md must not tell an agent to lift an audit token out of the suite file."""

from pathlib import Path

_AGENTS = Path(__file__).resolve().parents[1] / "AGENTS.md"


def test_agents_md_does_not_extract_a_suite_token() -> None:
    text = _AGENTS.read_text(encoding="utf-8")
    assert "AUDIT_WORK_" not in text
    assert "sed -n" not in text
