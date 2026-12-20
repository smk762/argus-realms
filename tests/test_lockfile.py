"""Python dependencies install from uv.lock, so a range in pyproject.toml cannot float under CI."""

import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import uv_lock  # noqa: E402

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
    project_name = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["name"]
    lock = tomllib.loads(text)
    missing = uv_lock.unpinned_direct_dependencies(lock, project_name, DIRECT)
    assert not missing, missing


def test_a_name_only_present_transitively_is_not_a_pinned_direct_dependency():
    """A package name anywhere in the lock is not a pinned direct dependency.

    The previous assertion only searched for ``name = "<dep>"``, so a dependency removed
    from the project but still pulled in by another package would pass.
    """
    text = """\
version = 1
requires-python = ">=3.12"

[[package]]
name = "demo"
dependencies = [
    { name = "kept" },
    { name = "no-version" },
]

[package.optional-dependencies]
dev = [
    { name = "pytest" },
]

[[package]]
name = "kept"
version = "1.2.3"
dependencies = [
    { name = "left-behind" },
]

[[package]]
name = "left-behind"
version = "9.9.9"

[[package]]
name = "pytest"
version = "8.0.0"

[[package]]
name = "no-version"
"""
    # The old check. It cannot tell a direct pin from a transitive package entry.
    assert '\nname = "left-behind"\n' in text
    lock = tomllib.loads(text)
    assert uv_lock.unpinned_direct_dependencies(lock, "demo", ("left-behind",)) == ["left-behind"]
    assert uv_lock.unpinned_direct_dependencies(lock, "demo", ("no-version",)) == ["no-version"]
    assert uv_lock.unpinned_direct_dependencies(lock, "demo", ("kept", "pytest")) == []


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
