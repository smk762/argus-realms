"""arena/scripts/vendor_agentify.py: git rev-parse is waited on with a timeout."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "arena" / "scripts"))

import vendor_agentify  # noqa: E402


def test_vendor_sync_waits_on_git_with_a_timeout(tmp_path, monkeypatch):
    seen: dict = {}

    def run(cmd, **kw):
        seen.update(kw)
        if "timeout" not in kw:
            raise AssertionError("git rev-parse waits forever")

        class Result:
            stdout = "a" * 40

        return Result()

    monkeypatch.setattr(vendor_agentify.subprocess, "run", run)
    vendor = tmp_path / "vendor"
    vendor.mkdir()
    monkeypatch.setattr(vendor_agentify, "VENDOR", vendor)
    monkeypatch.setattr(vendor_agentify, "PIN", vendor / "pin.json")
    checkout = tmp_path / "checkout"
    skill = checkout / vendor_agentify.SKILL
    (skill / "runtime").mkdir(parents=True)
    (skill / "runtime" / "x.js").write_text("x")
    (skill / "scripts").mkdir()
    (skill / "scripts" / "build_network.mjs").write_text("x")
    (skill / "templates" / "bridge").mkdir(parents=True)
    (skill / "templates" / "network.hocon").write_text("x")
    (skill / "templates" / "bridge" / "index.html").write_text("x")
    (checkout / "LICENSE").write_text("Apache")
    vendor_agentify.sync(checkout)
    assert seen["timeout"] == 30
