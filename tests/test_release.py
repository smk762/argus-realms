"""What a v* tag publishes: the version's CHANGELOG section, and an image whose `latest` only a final release moves."""

import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import release_notes  # noqa: E402

JOBS = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text())["jobs"]


def _step(job: str, name: str) -> str:
    return next(s["run"] for s in JOBS[job]["steps"] if s.get("name") == name)


def _run(script: str, tmp_path: Path, ref: str) -> list[str]:
    """The commands a step would run for `ref`, with docker and gh replaced by stubs that only write them down."""
    log = tmp_path / "log"
    stub = f'docker() {{ echo "docker $*" >> {log}; }}\ngh() {{ echo "gh $*" >> {log}; [ "$2" != view ]; }}\n'
    env = {"PATH": "/usr/bin:/bin", "GITHUB_REF_NAME": ref, "IMAGE": "img", "GITHUB_ACTOR": "a", "GHCR_TOKEN": "t"}
    subprocess.run(["bash", "-e", "-c", stub + script], env={**env, "RUNNER_TEMP": str(tmp_path)}, check=True)
    return log.read_text().splitlines()


def test_a_version_s_notes_are_its_own_section_only():
    text = "# Changelog\n\n## [Unreleased]\n\n- next\n\n## [1.1.0] - 2026-01-02\n\n### Added\n\n- b\n\n## [1.0.0] - x\n\n- a\n"
    assert release_notes.section(text, "1.1.0") == "### Added\n\n- b"
    assert release_notes.section(text, "1.0.0") == "- a"
    assert release_notes.section(text, "1.1") == ""


def test_a_tag_without_notes_fails_the_notes_check(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["release_notes.py", "v99.0.0"])
    with pytest.raises(SystemExit, match="no notes for 99.0.0"):
        release_notes.main()


def _notes_problems(job: dict) -> list[str]:
    """Why the notes job could pass without its check passing."""
    steps = [step for step in job["steps"] if "release_notes.py" in step.get("run", "")]
    if not steps:
        return ["no step runs release_notes.py"]
    problems = [f"`if` on {node.get('run', 'the job')!r}" for node in (job, *steps) if "if" in node]
    problems += ["continue-on-error" for node in (job, *job["steps"]) if "continue-on-error" in node]
    # The command and nothing else: `|| true`, a pipe or a second line could swallow its exit status.
    command = r'python3 scripts/release_notes\.py "\$GITHUB_REF_NAME"'
    problems += [f"not the bare check: {s['run']!r}" for s in steps if not re.fullmatch(command, s["run"].strip())]
    return problems


@pytest.mark.parametrize(
    "change",
    [
        {"run": 'python3 scripts/release_notes.py "$GITHUB_REF_NAME" || true'},
        {"run": 'python3 scripts/release_notes.py "$GITHUB_REF_NAME"\necho done'},
        {"if": "false"},
        {"continue-on-error": True},
    ],
)
def test_the_notes_job_check_rejects_a_step_that_could_pass_anyway(change):
    step = {"run": 'python3 scripts/release_notes.py "$GITHUB_REF_NAME"'}
    assert _notes_problems({"steps": [step]}) == []
    assert _notes_problems({"steps": [{**step, **change}]})


def test_nothing_is_published_unless_the_notes_job_passes():
    assert _notes_problems(JOBS["notes"]) == []
    assert JOBS["image"]["needs"] == "notes" and JOBS["github-release"]["needs"] == "image"
    # An `if:` with always() or failure() would run a job after the one it needs had failed.
    for job in ("image", "github-release"):
        assert "if" not in JOBS[job], job


def test_every_released_version_has_notes_newest_first():
    text = release_notes.CHANGELOG.read_text()
    versions = re.findall(r"^## \[(\d+\.\d+\.\d+)\] - \d{4}-\d\d-\d\d$", text, re.M)
    assert {"0.1.0", "0.2.0"} <= set(versions)
    assert versions == sorted(versions, key=lambda v: [int(n) for n in v.split(".")], reverse=True)
    assert all(release_notes.section(text, v) for v in versions)
    assert "## [Unreleased]" in text


@pytest.mark.parametrize(
    ("ref", "tags"),
    [("v0.3.0", ["0.3.0", "0.3", "latest"]), ("v0.3.0-rc1", ["0.3.0-rc1"]), ("v0.3.0rc1", ["0.3.0rc1"])],
)
def test_only_a_final_release_moves_latest(tmp_path, ref, tags):
    ran = _run(_step("image", "Push"), tmp_path, ref)
    assert [c.split("img:")[1] for c in ran if c.startswith("docker push")] == tags
    (released,) = [
        c for c in _run(_step("github-release", "Create or update the GitHub Release"), tmp_path, ref) if "create" in c
    ]
    assert ("--latest" in released) == ("latest" in tags) and ("--prerelease" in released) != ("latest" in tags)


def test_only_the_job_that_publishes_may_write():
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text())
    assert workflow["permissions"] == {"contents": "read"}
    assert "permissions" not in JOBS["notes"]
    assert JOBS["image"]["permissions"] == {"contents": "read", "packages": "write"}
    assert JOBS["github-release"]["permissions"] == {"contents": "write"}


def test_the_deploy_doc_says_which_commits_reach_production():
    pages = yaml.safe_load((ROOT / ".github" / "workflows" / "pages.yml").read_text())["jobs"]["deploy"]["steps"]
    # The step's input, not the file's text: the header comment says `prod-from: tag` too.
    assert [s["with"].get("prod-from") for s in pages if s.get("with", {}).get("step") == "check"] == ["tag"]
    doc = (ROOT / "docs" / "deploy.md").read_text().split("## 6. Build and deploy")[1].split("\n**")[0]
    assert "to staging" in doc and "to production from a `v*` release tag" in doc
