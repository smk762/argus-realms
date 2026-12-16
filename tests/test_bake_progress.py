"""bakes/progress.py: a job from the plan never reads outside the maps directory."""

import importlib.util
import sys
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "bake_progress", Path(__file__).resolve().parents[1] / "bakes" / "progress.py"
)
assert _SPEC is not None and _SPEC.loader is not None
progress = importlib.util.module_from_spec(_SPEC)
sys.modules["bake_progress"] = progress
_SPEC.loader.exec_module(progress)


def test_a_job_path_cannot_leave_the_maps_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    maps = tmp_path / "maps"
    (maps / "cook-strait").mkdir(parents=True)
    (maps / "cook-strait" / "fantasy.pmtiles").write_bytes(b"ok")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "fantasy.pmtiles").write_bytes(b"secret")
    plan = tmp_path / "plan.sh"
    plan.write_text("--out /data/out/atlas/cook-strait\n--out /data/out/atlas/../outside\n")
    monkeypatch.setattr(progress, "MAPS", str(maps))  # read from ATLAS_MAPS at import
    with pytest.raises(ValueError, match="outside"):
        progress.main(str(plan))
    assert outside.joinpath("fantasy.pmtiles").read_bytes() == b"secret"
