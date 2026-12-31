"""Python dependencies install from uv.lock, so a range in pyproject.toml cannot float under CI."""

import re
import sys
import tomllib
from pathlib import Path

import pytest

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


def test_a_missing_or_duplicated_root_package_is_an_error():
    lock = {"package": [{"name": "other", "dependencies": [{"name": "kept"}]}]}
    with pytest.raises(ValueError, match="demo"):
        uv_lock.direct_dependency_names(lock, "demo")
    doubled = {"package": [{"name": "demo"}, {"name": "demo"}]}
    with pytest.raises(ValueError, match="2"):
        uv_lock.direct_dependency_names(doubled, "demo")
    underscored = {"package": [{"name": "atlas-realms", "dependencies": [{"name": "h3"}]}]}
    assert uv_lock.direct_dependency_names(underscored, "atlas_realms") == {"h3"}


def test_pep508_requirement_strings_count_as_distribution_names():
    assert uv_lock.dependency_names(["numpy>=1.26", "requests[socks]==2.31", "pkg ; python_version<'3.11'"]) == {
        "numpy",
        "requests",
        "pkg",
    }


@pytest.mark.parametrize("spec", ["pkg@https://example.com/p.whl", "pkg(>=1.0)", "pkg\t>=1.0", "pkg,"])
def test_a_requirement_name_ends_at_any_separator(spec):
    assert uv_lock.dependency_names([spec]) == {"pkg"}


def test_a_dependency_group_entry_is_a_direct_dependency():
    lock = {"package": [{"name": "demo", "dev-dependencies": {"dev": [{"name": "pytest"}]}}]}
    assert uv_lock.direct_dependency_names(lock, "demo") == {"pytest"}


def _sync_args_are_locked(args: str) -> bool:
    return "--locked" in args or "--frozen" in args


def _assert_every_sync_is_locked(text: str, *, makefile: bool = False, label: str = "") -> None:
    pattern = r"\$\(UV\) sync\b([^\n]*)" if makefile else r"uv sync\b([^\n]*)"
    found = list(re.finditer(pattern, text))
    assert found, f"{label or ('Makefile' if makefile else 'text')} has no uv sync"
    for match in found:
        assert _sync_args_are_locked(match.group(1)), label or match.group(0)


def _assert_no_unlocked_pip_install(text: str, *, label: str = "") -> None:
    for line in text.splitlines():
        if re.search(r"\bpip3?\s+install\b", line) and "--require-hashes" not in line:
            raise AssertionError(f"unlocked pip install in {label or 'workflow'}: {line.strip()}")


def test_install_uses_the_lock():
    _assert_every_sync_is_locked((ROOT / "Makefile").read_text(), makefile=True)
    # GitHub Actions runs both extensions. An empty match must fail: a missing or
    # renamed workflows directory, or only *.yaml files, would otherwise pass.
    workflows_dir = ROOT / ".github" / "workflows"
    workflows = [*workflows_dir.glob("*.yml"), *workflows_dir.glob("*.yaml")]
    assert workflows, "no workflow files found"
    for path in workflows:
        text = path.read_text()
        assert "uv pip install" not in text, path.name
        _assert_no_unlocked_pip_install(text, label=path.name)
        if "uv sync" in text:
            _assert_every_sync_is_locked(text, label=path.name)


def test_lock_check_rejects_a_second_unlocked_uv_sync():
    mixed = "run: uv sync --locked --python 3.12\nrun: uv sync --python 3.12\n"
    with pytest.raises(AssertionError):
        _assert_every_sync_is_locked(mixed)
    makefile = "install:\n\t$(UV) sync --locked --python 3.12\nextra:\n\t$(UV) sync --python 3.12\n"
    with pytest.raises(AssertionError):
        _assert_every_sync_is_locked(makefile, makefile=True)


@pytest.mark.parametrize("makefile", [False, True])
def test_lock_check_rejects_text_with_no_uv_sync(makefile):
    with pytest.raises(AssertionError, match="has no uv sync"):
        _assert_every_sync_is_locked("run: make test\n", makefile=makefile)


def _assert_every_run_is_no_sync(text: str) -> None:
    pattern = r"\$\(UV\) run\b([^\n]*)"
    found = list(re.finditer(pattern, text))
    assert found, "Makefile has no $(UV) run commands"
    for match in found:
        assert "--no-sync" in match.group(1), f"recipe omits --no-sync: {match.group(0)}"


def test_every_run_recipe_uses_no_sync():
    _assert_every_run_is_no_sync((ROOT / "Makefile").read_text())


def test_run_recipe_check_rejects_uv_run_without_no_sync():
    recipe = "test:\n\t$(UV) run pytest\n"
    with pytest.raises(AssertionError, match="omits --no-sync"):
        _assert_every_run_is_no_sync(recipe)


def test_lock_check_rejects_unlocked_pip_install():
    with pytest.raises(AssertionError, match="unlocked pip install"):
        _assert_no_unlocked_pip_install('      - run: pip install "pillow>=10.0"\n', label="ci.yml")
    with pytest.raises(AssertionError, match="unlocked pip install"):
        _assert_no_unlocked_pip_install("      - run: python3 -m pip install requests\n", label="ci.yml")
    _assert_no_unlocked_pip_install("      - run: pip install --require-hashes -r req.txt\n", label="ci.yml")
