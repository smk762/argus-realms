"""The arena chat's agent runtime, vendored from cognizant-ai-labs/agentic-web (Apache-2.0) at a pinned commit.

    python arena/scripts/vendor_agentify.py sync <agentic-web checkout>   # copy the files in, rewrite the pin
    python arena/scripts/vendor_agentify.py check                         # every file matches the pin, none extra

Upstream changes often, so the copy is pinned: `arena/vendor/agentify-website/pin.json` records the commit and the
sha256 of every file. Never edit the copies; re-sync. The LangChain bundle (`runtime/generated/agent-runner.bundle.js`,
1.5 MB) is left out: the runtime loads it only for `?runner=langchain` on a non-static deployment, and the arena is
static.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VENDOR = ROOT / "arena/vendor/agentify-website"
PIN = VENDOR / "pin.json"
REPO = "https://github.com/cognizant-ai-labs/agentic-web"
SKILL = "skills/agentify-website"
# What the arena uses: the browser runtime, the network build (and the template and bridge page it reads), the licence.
KEEP = ("runtime/", "scripts/build_network.mjs", "templates/network.hocon", "templates/bridge/")
LEAVE_OUT = {"runtime/generated/agent-runner.bundle.js"}


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _wanted(skill: Path) -> list[str]:
    out = []
    for p in sorted(skill.rglob("*")):
        rel = p.relative_to(skill).as_posix()
        if p.is_file() and rel.startswith(KEEP) and rel not in LEAVE_OUT:
            out.append(rel)
    return out


def sync(checkout: Path) -> None:
    skill = checkout / SKILL
    dirty = subprocess.run(
        ["git", "-C", str(checkout), "status", "--porcelain", "--", SKILL, "LICENSE"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()
    if dirty:
        sys.exit(f"{checkout} has uncommitted changes under {SKILL} or LICENSE; pin would not match HEAD")
    commit = subprocess.run(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()
    if VENDOR.exists():
        shutil.rmtree(VENDOR)
    files = {}
    for rel in _wanted(skill):
        dest = VENDOR / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(skill / rel, dest)
        files[rel] = _sha(dest)
    shutil.copyfile(checkout / "LICENSE", VENDOR / "LICENSE")
    files["LICENSE"] = _sha(VENDOR / "LICENSE")
    pin = {
        "repo": REPO,
        "path": SKILL,
        "commit": commit,
        "left_out": sorted(LEAVE_OUT),
        "files": dict(sorted(files.items())),
    }
    PIN.write_text(json.dumps(pin, indent=2) + "\n")
    print(f"vendored {len(files)} files from {REPO} at {commit[:12]}")


def problems() -> list[str]:
    """Every way the vendored copy differs from its pin: an edited, missing or extra file."""
    pin = json.loads(PIN.read_text())
    out = []
    for rel, sha in pin["files"].items():
        p = VENDOR / rel
        if not p.is_file():
            out.append(f"missing: {rel}")
        elif _sha(p) != sha:
            out.append(f"edited: {rel} (re-sync it, never edit the copy)")
    for p in VENDOR.rglob("*"):
        rel = p.relative_to(VENDOR).as_posix()
        if p.is_file() and rel != "pin.json" and rel not in pin["files"]:
            out.append(f"not in the pin: {rel}")
    return out


def main(argv: list[str]) -> int:
    if argv[:1] == ["sync"] and len(argv) == 2:
        sync(Path(argv[1]).resolve())
        return 0
    if argv == ["check"]:
        bad = problems()
        for b in bad:
            print(f"arena/vendor/agentify-website: {b}", file=sys.stderr)
        return 1 if bad else 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
