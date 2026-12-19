"""Python dependencies install from uv.lock, so a range in pyproject.toml cannot float under CI."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIRECT = (
    "argus-atlas",
    "argus-cortex",
    "h3",
    "psycopg",
    "pydantic",
    "structlog",
    "fastapi",
    "pytest",
    "ruff",
)


def test_uv_lock_pins_every_direct_dependency():
    text = (ROOT / "uv.lock").read_text()
    assert text.startswith("version = 1\n")
    assert 'requires-python = ">=3.12"' in text
    for name in DIRECT:
        assert f'\nname = "{name}"\n' in text


def test_install_uses_the_lock():
    assert "sync --locked" in (ROOT / "Makefile").read_text()
    # GitHub Actions runs both extensions. An empty match must fail: a missing or
    # renamed workflows directory, or only *.yaml files, would otherwise pass.
    workflows_dir = ROOT / ".github" / "workflows"
    workflows = [*workflows_dir.glob("*.yml"), *workflows_dir.glob("*.yaml")]
    assert workflows, "no workflow files found"
    for path in workflows:
        text = path.read_text()
        assert "uv pip install" not in text, path.name
        if "uv sync" in text:
            assert "uv sync --locked" in text, path.name
