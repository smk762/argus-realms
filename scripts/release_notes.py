"""Print a version's CHANGELOG.md section: the GitHub Release's notes (.github/workflows/release.yml).

    python scripts/release_notes.py v0.3.0

Exits 1 when the version has no section, or an empty one, so a tag without notes publishes nothing.
"""

import sys
from pathlib import Path

CHANGELOG = Path(__file__).resolve().parent.parent / "CHANGELOG.md"


def section(text: str, version: str) -> str:
    """What stands under `## [version]`, up to the next `## [`; "" when there is none."""
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.startswith(f"## [{version}]")), None)
    if start is None:
        return ""
    end = next((i for i, ln in enumerate(lines[start + 1 :], start + 1) if ln.startswith("## [")), len(lines))
    return "\n".join(lines[start + 1 : end]).strip()


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: release_notes.py <tag>")
    version = sys.argv[1].removeprefix("v")
    notes = section(CHANGELOG.read_text(encoding="utf-8"), version)
    if not notes:
        sys.exit(f"{CHANGELOG.name} has no notes for {version}: add a `## [{version}] - YYYY-MM-DD` section")
    print(notes)


if __name__ == "__main__":
    main()
