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


def workflow_files(root: Path) -> list[Path]:
    """Every workflow GitHub runs: both the `.yml` and `.yaml` extensions."""
    return sorted([*root.glob("*.yml"), *root.glob("*.yaml")])


def test_workflow_files_include_the_yaml_extension(tmp_path):
    (tmp_path / "a.yml").write_text("jobs: {}\n")
    (tmp_path / "b.yaml").write_text("jobs: {}\n")
    assert [f.name for f in workflow_files(tmp_path)] == ["a.yml", "b.yaml"]


def test_every_step_action_is_pinned_to_a_commit_sha():
    files = workflow_files(WORKFLOWS)
    assert files
    floating = [
        f"{f.name}: {uses}"
        for f in files
        for uses in step_actions(yaml.safe_load(f.read_text()))
        if not PINNED.match(uses)
    ]
    assert not floating, "pin these to a full commit SHA (keep the tag as a comment):\n" + "\n".join(floating)


def test_a_running_pages_deploy_is_not_cancelled():
    """The two sites deploy in sequence. Cancelling between them leaves them on different tile sets."""
    job = yaml.safe_load((WORKFLOWS / "pages.yml").read_text())["jobs"]["deploy"]
    assert job["concurrency"]["cancel-in-progress"] is False
