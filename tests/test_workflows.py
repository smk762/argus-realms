"""GitHub workflows: every step's action is pinned to a commit, since a tag or branch can be repointed under us."""

import os
import re
import subprocess
from pathlib import Path

import pytest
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


ATLAS_TILE, REALMS_TILE = "dist/static/tiles/nz/antique/5/1/2.png", "arena/dist/tiles/nz/antique/5/1/2.webp"


@pytest.mark.parametrize(
    ("files", "ok"),
    [
        ([ATLAS_TILE, REALMS_TILE], True),
        ([ATLAS_TILE, REALMS_TILE, "dist/static/tiles/iceland/labels.geojson"], False),  # an area without a tile
        ([ATLAS_TILE, REALMS_TILE, "arena/dist/tiles/iceland/sea-antique.png"], False),  # a region without one
        ([REALMS_TILE], False),  # no area at all
        ([ATLAS_TILE], False),  # no region at all
    ],
)
def test_the_post_deploy_check_fails_when_there_is_no_tile_to_check(tmp_path, files, ok):
    """Every URL answers 200 here, the site roots included, so only a missing tile can fail the step."""
    steps = yaml.safe_load((WORKFLOWS / "pages.yml").read_text())["jobs"]["deploy"]["steps"]
    script = next(s["run"] for s in steps if "live()" in s.get("run", ""))
    for name in files:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x")
    curl = tmp_path / "bin" / "curl"
    curl.parent.mkdir()
    curl.write_text('#!/bin/sh\nfor url; do :; done\necho "$url" >> urls\nprintf 200\n')
    curl.chmod(0o755)
    env = {
        "PATH": f"{curl.parent}:{os.environ['PATH']}",
        "ATLAS": "https://atlas.test",
        "REALMS": "https://realms.test",
    }
    run = subprocess.run(
        ["bash", "-e", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60
    )
    assert (run.returncode == 0) is ok, run.stdout + run.stderr
    if ok:
        urls = (tmp_path / "urls").read_text().split()
        assert urls == [
            "https://atlas.test/tiles/nz/antique/5/1/2.png",
            "https://realms.test/tiles/nz/antique/5/1/2.webp",
        ]


def test_pins_job_loads_trust_roots_from_base_branch_on_pull_requests():
    """A PR must not approve its own action digests or signer keys by editing `.bolt/` in the PR head."""
    steps = yaml.safe_load((WORKFLOWS / "ci.yml").read_text())["jobs"]["pins"]["steps"]
    base_checkouts = [
        s
        for s in steps
        if s.get("if") == "github.event_name == 'pull_request'"
        and (s.get("with") or {}).get("ref") == "${{ github.base_ref }}"
        and (s.get("with") or {}).get("sparse-checkout") == ".bolt"
    ]
    assert len(base_checkouts) == 1, "pins job must check out .bolt from github.base_ref on pull_request"
    assert PINNED.match(base_checkouts[0]["uses"])
    base_path = base_checkouts[0]["with"]["path"]

    load_step = next((s for s in steps if "allowedSignersFile" in (s.get("run") or "")), None)
    assert load_step is not None
    run = load_step["run"]
    assert "$GITHUB_WORKSPACE/.bolt/argus-ci-release-signers" not in run
    for root_file in ("argus-ci-release-signers", "policy", "pins.lock"):
        assert f"{base_path}/.bolt/{root_file}" in run, f"missing base-branch trust root copy for {root_file}"

    codeowners = (WORKFLOWS.parent / "CODEOWNERS").read_text()
    assert any(line.strip().startswith("/.bolt/") for line in codeowners.splitlines())
