"""GitHub workflows: every step's action is pinned to a commit, since a tag or branch can be repointed under us."""

import re
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
PINNED = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def step_actions(workflow: dict) -> list[str]:
    """The `uses:` of every step (job-level `uses:` calls a reusable suite workflow, versioned by the suite)."""
    return [
        step["uses"]
        for job in (workflow.get("jobs") or {}).values()
        for step in job.get("steps") or []
        if "uses" in step and not step["uses"].startswith("./")
    ]


def test_every_step_action_is_pinned_to_a_commit_sha():
    files = sorted(WORKFLOWS.glob("*.yml"))
    assert files
    floating = [
        f"{f.name}: {uses}"
        for f in files
        for uses in step_actions(yaml.safe_load(f.read_text()))
        if not PINNED.match(uses)
    ]
    assert not floating, "pin these to a full commit SHA (keep the tag as a comment):\n" + "\n".join(floating)
