"""CI's Bombadil step: a property violation is a warning, and a run that fails any other way fails the job."""

import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
STEPS = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["jobs"]["bombadil"]["steps"]
(STEP,) = [s["run"] for s in STEPS if "arena-bombadil" in s.get("run", "")]

VIOLATION = "no_errors was violated:"


@pytest.mark.parametrize(
    ("lines", "error", "status"),
    [
        ([], 0, 0),
        ([VIOLATION], 2, 0),  # Bombadil's status for a violation
        ([VIOLATION], 1, 2),  # anything else failed too, violation or not
        ([VIOLATION], 101, 2),
        ([], 2, 2),  # the run never got as far as checking a property
    ],
)
def test_only_a_violation_is_a_warning(tmp_path, lines, error, status):
    printed = "".join(f"echo '{line}'; " for line in lines)
    failed = f"echo 'make: *** [Makefile:120: arena-bombadil] Error {error}' >&2; return 2; " if error else ""
    stub = f"make() {{ {printed}{failed}:; }}\n"
    got = subprocess.run(["bash", "-e", "-c", stub + STEP], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert got.returncode == status, got.stdout + got.stderr
    assert ("::warning" in got.stdout) == bool(lines)
