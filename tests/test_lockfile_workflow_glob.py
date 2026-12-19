"""The lock check must fail on the inputs it used to skip: no workflow files, or a *.yaml workflow."""

from pathlib import Path

import pytest

from tests.test_lockfile import ROOT, test_install_uses_the_lock

WORKFLOWS = ROOT / ".github" / "workflows"


def _only(pattern_files: dict[str, list[Path]]):
    """Return a Path.glob that substitutes workflow matches and leaves every other glob alone."""
    real = Path.glob

    def glob(self, pattern):
        if self == WORKFLOWS and pattern in pattern_files:
            return iter(pattern_files[pattern])
        return real(self, pattern)

    return glob


def test_lock_check_fails_when_no_workflow_files_are_found(monkeypatch):
    monkeypatch.setattr(Path, "glob", _only({"*.yml": [], "*.yaml": []}))
    with pytest.raises(AssertionError, match="no workflow files found"):
        test_install_uses_the_lock()


def test_lock_check_rejects_an_unlocked_yaml_workflow(monkeypatch, tmp_path):
    probe = tmp_path / "extra.yaml"
    probe.write_text("run: uv sync\n")
    monkeypatch.setattr(Path, "glob", _only({"*.yml": [], "*.yaml": [probe]}))
    with pytest.raises(AssertionError, match="extra.yaml"):
        test_install_uses_the_lock()


def test_lock_check_rejects_uv_pip_install_in_a_yaml_workflow(monkeypatch, tmp_path):
    probe = tmp_path / "extra.yaml"
    probe.write_text("run: uv pip install something\n")
    monkeypatch.setattr(Path, "glob", _only({"*.yml": [], "*.yaml": [probe]}))
    with pytest.raises(AssertionError, match="extra.yaml"):
        test_install_uses_the_lock()
