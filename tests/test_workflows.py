"""GitHub workflows: every step's action is pinned to a commit, since a tag or branch can be repointed under us."""

import os
import re
import shlex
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


def _assert_verify_step_uses_only_staged_trust_roots(verify_run: str) -> None:
    """Reject any workspace .bolt path reference and require the exact staged verify commands."""
    assert not re.search(r"""(?:^|[\s"'=/\\:])\.bolt(?:/|[\s"']|$)""", verify_run, re.MULTILINE), (
        f"verify step must not reference .bolt in the workspace:\n{verify_run}"
    )
    assert 'gpg.ssh.allowedSignersFile "$RUNNER_TEMP/bolt-trust/argus-ci-release-signers"' in verify_run
    assert '--policy "$RUNNER_TEMP/bolt-trust/policy"' in verify_run
    assert '--lockfile "$RUNNER_TEMP/bolt-trust/pins.lock"' in verify_run

    joined = re.sub(r"\\\r?\n", " ", verify_run)
    commands = [shlex.split(line) for line in joined.splitlines() if line.strip()]
    assert commands == [
        [
            "git",
            "config",
            "--global",
            "gpg.ssh.allowedSignersFile",
            "$RUNNER_TEMP/bolt-trust/argus-ci-release-signers",
        ],
        [
            "git",
            "bolt",
            "verify",
            "pins",
            "--policy",
            "$RUNNER_TEMP/bolt-trust/policy",
            "--lockfile",
            "$RUNNER_TEMP/bolt-trust/pins.lock",
        ],
    ], f"unexpected commands or flags in verify step:\n{verify_run}"


def bolt_codeowners_line_names_owner(line: str) -> bool:
    """A `/.bolt/` CODEOWNERS rule counts only when an @owner token follows the path."""
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return False
    # An inline comment is not an owner: `/.bolt/ # @someone` leaves the path unowned.
    parts = stripped.split("#", 1)[0].split()
    if not parts or not parts[0].startswith("/.bolt/"):
        return False
    return any(token.startswith("@") and len(token) > 1 for token in parts[1:])


def test_pins_job_loads_trust_roots_from_base_branch_on_pull_requests():
    """A PR must not approve its own action digests or signer keys, nor hijack the base checkout via a symlink."""
    steps = yaml.safe_load((WORKFLOWS / "ci.yml").read_text())["jobs"]["pins"]["steps"]
    base_checkouts = [
        (idx, s)
        for idx, s in enumerate(steps)
        if s.get("if") == "github.event_name == 'pull_request'"
        and (s.get("with") or {}).get("ref") == "refs/heads/${{ github.base_ref }}"
        and ".bolt" in str((s.get("with") or {}).get("sparse-checkout") or "").splitlines()
    ]
    assert len(base_checkouts) == 1, (
        "pins job must check out .bolt from refs/heads/${{ github.base_ref }} on pull_request"
    )
    base_idx, base_checkout = base_checkouts[0]
    assert PINNED.match(base_checkout["uses"])
    base_path = base_checkout["with"]["path"]

    pr_checkouts = [
        idx for idx, s in enumerate(steps) if idx != base_idx and (s.get("uses") or "").startswith("actions/checkout@")
    ]
    assert len(pr_checkouts) == 1
    pr_idx = pr_checkouts[0]
    assert base_idx < pr_idx, "base trust roots must be checked out before the PR tree to prevent symlink clobbering"

    stage_steps = [
        (idx, s)
        for idx, s in enumerate(steps)
        if s.get("if") == "github.event_name == 'pull_request'" and f"{base_path}/.bolt/" in (s.get("run") or "")
    ]
    assert len(stage_steps) == 1
    stage_idx, stage_step = stage_steps[0]
    assert base_idx < stage_idx < pr_idx, (
        "base trust roots must be staged into RUNNER_TEMP and cleaned before PR checkout"
    )
    stage_run = stage_step["run"]
    rm_cmd = f"rm -rf {base_path}"
    assert rm_cmd in stage_run
    rm_at = stage_run.index(rm_cmd)
    for root_file in ("argus-ci-release-signers", "policy", "pins.lock"):
        cp_cmd = f'cp {base_path}/.bolt/{root_file} "$RUNNER_TEMP/bolt-trust/{root_file}"'
        assert cp_cmd in stage_run
        assert stage_run.index(cp_cmd) < rm_at, (
            "trust roots must be copied into RUNNER_TEMP before the base checkout is removed"
        )

    verify_step = next((s for s in steps if "git bolt verify pins" in (s.get("run") or "")), None)
    assert verify_step is not None
    _assert_verify_step_uses_only_staged_trust_roots(verify_step["run"])

    codeowners = (WORKFLOWS.parent / "CODEOWNERS").read_text()
    assert any(bolt_codeowners_line_names_owner(line) for line in codeowners.splitlines()), (
        "changes to .bolt/ must name a CODEOWNERS owner (@user or @org/team)"
    )


def test_pins_job_loads_git_bolt_verifier_from_base_branch_on_pull_requests():
    """On pull requests, git-bolt's URL and SHA-256 must be staged from the base branch, not taken from PR env."""
    steps = yaml.safe_load((WORKFLOWS / "ci.yml").read_text())["jobs"]["pins"]["steps"]
    base_checkout = next(
        (
            s
            for s in steps
            if s.get("if") == "github.event_name == 'pull_request'"
            and (s.get("with") or {}).get("ref") == "refs/heads/${{ github.base_ref }}"
        ),
        None,
    )
    assert base_checkout is not None
    sparse_entries = [
        line.strip()
        for line in str((base_checkout.get("with") or {}).get("sparse-checkout") or "").splitlines()
        if line.strip()
    ]
    assert ".github/workflows/ci.yml" in sparse_entries, (
        "base checkout must include .github/workflows/ci.yml so git-bolt URL and SHA-256 come from base"
    )
    base_path = base_checkout["with"]["path"]

    stage_step = next(
        (
            s
            for s in steps
            if s.get("if") == "github.event_name == 'pull_request'" and f"{base_path}/.bolt/" in (s.get("run") or "")
        ),
        None,
    )
    assert stage_step is not None
    stage_run = stage_step["run"]
    rm_at = stage_run.index(f"rm -rf {base_path}")
    for staged in ("git-bolt.url", "git-bolt.sha256"):
        assert f"{base_path}/.github/workflows/ci.yml" in stage_run
        staged_ref = f'"$RUNNER_TEMP/bolt-trust/{staged}"'
        assert staged_ref in stage_run
        assert stage_run.index(staged_ref) < rm_at

    install_step = next((s for s in steps if s.get("name") == "Install git-bolt"), None)
    assert install_step is not None
    install_run = install_step["run"]
    for git_bolt_var in ("GIT_BOLT_URL", "GIT_BOLT_SHA256"):
        assert f"${git_bolt_var}" not in install_run, f"Install git-bolt must not read PR env {git_bolt_var}"
        assert f"${{{git_bolt_var}}}" not in install_run, f"Install git-bolt must not read PR env {git_bolt_var}"
        assert git_bolt_var not in (install_step.get("env") or {}), (
            f"Install git-bolt must not map PR env {git_bolt_var}"
        )
    assert '"$RUNNER_TEMP/bolt-trust/git-bolt.url"' in install_run
    assert '"$RUNNER_TEMP/bolt-trust/git-bolt.sha256"' in install_run


_VALID_VERIFY_RUN = (
    'git config --global gpg.ssh.allowedSignersFile "$RUNNER_TEMP/bolt-trust/argus-ci-release-signers"\n'
    "git bolt verify pins \\\n"
    '  --policy "$RUNNER_TEMP/bolt-trust/policy" \\\n'
    '  --lockfile "$RUNNER_TEMP/bolt-trust/pins.lock"\n'
)
_TRUST_ROOT_FILES = ("argus-ci-release-signers", "policy", "pins.lock")
_WORKSPACE_BOLT_PREFIXES = (
    "$GITHUB_WORKSPACE/.bolt/",
    "${GITHUB_WORKSPACE}/.bolt/",
    "./.bolt/",
    ".bolt/",
    "$PWD/.bolt/",
)


@pytest.mark.parametrize(
    "bad_run",
    [
        *(
            _VALID_VERIFY_RUN.replace(f"$RUNNER_TEMP/bolt-trust/{root_file}", f"{prefix}{root_file}")
            for root_file in _TRUST_ROOT_FILES
            for prefix in _WORKSPACE_BOLT_PREFIXES
        ),
        *(
            _VALID_VERIFY_RUN.rstrip() + f' {flag} "{prefix}{root_file}"\n'
            for flag, root_file in (("--policy", "policy"), ("--lockfile", "pins.lock"))
            for prefix in _WORKSPACE_BOLT_PREFIXES
        ),
        _VALID_VERIFY_RUN.replace('"$RUNNER_TEMP/bolt-trust/policy"', "'$RUNNER_TEMP/bolt-trust/policy'"),
        _VALID_VERIFY_RUN.rstrip() + " --allow-unpinned\n",
        _VALID_VERIFY_RUN + "git config --global gpg.ssh.allowedSignersFile /tmp/other\n",
        "cd .bolt && git bolt verify pins --policy policy --lockfile pins.lock\n",
    ],
)
def test_pins_verify_check_rejects_workspace_trust_roots_and_extra_flags(bad_run):
    """The verify-step guard must reject every workspace .bolt path form, trust-root file, and flag override."""
    with pytest.raises(AssertionError):
        _assert_verify_step_uses_only_staged_trust_roots(bad_run)


def test_pins_verify_check_accepts_staged_verify_run():
    _assert_verify_step_uses_only_staged_trust_roots(_VALID_VERIFY_RUN)


def test_ci_checks_branch_rules():
    jobs = yaml.safe_load((WORKFLOWS / "ci.yml").read_text())["jobs"]
    uses = jobs.get("branch-rules", {}).get("uses", "")
    assert uses.startswith("smk762/argus-ci/.github/workflows/branch-rules.yml@")
    assert PINNED.match(uses)
