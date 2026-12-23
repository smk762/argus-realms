"""A /.bolt/ CODEOWNERS line with no owner must not satisfy the pins-job trust-root check."""

from pathlib import Path

import pytest

from tests.test_workflows import test_pins_job_loads_trust_roots_from_base_branch_on_pull_requests

# Each of these still starts with `/.bolt/`, which is all the old check required.
OWNERLESS = (
    "/.bolt/\n",
    "/.bolt/ not-an-owner\n",
    "# /.bolt/ @smk762\n",
    "/.bolt/ # @smk762\n",
    "/.bolt/ @\n",
    "  /.bolt/   \n",
)


def _codeowners(monkeypatch, text: str) -> None:
    real = Path.read_text

    def read_text(self, *args, **kwargs):
        if self.name == "CODEOWNERS":
            return text
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)


def test_a_bolt_codeowners_line_without_an_owner_is_rejected(monkeypatch):
    """The pins check reads CODEOWNERS; a path with no @owner must not pass."""
    for text in OWNERLESS:
        _codeowners(monkeypatch, text)
        with pytest.raises(AssertionError, match="CODEOWNERS owner"):
            test_pins_job_loads_trust_roots_from_base_branch_on_pull_requests()


def test_a_bolt_codeowners_line_with_an_owner_is_accepted(monkeypatch):
    _codeowners(monkeypatch, "/.bolt/ @smk762\n")
    test_pins_job_loads_trust_roots_from_base_branch_on_pull_requests()
