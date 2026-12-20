"""bakes/progress.py: how far a bake plan has got, from the files it has written."""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "bakes" / "progress.py"


@pytest.fixture
def progress(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("bakes_progress", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "MAPS", str(tmp_path / "maps"))
    return mod


def plan(tmp_path, *jobs):
    p = tmp_path / "plan.sh"
    p.write_text("".join(f"$RUN argus-atlas chunk --out /data/out/atlas/{j}\n" for j in jobs))
    return str(p)


def bake(d):
    d.mkdir(parents=True)
    (d / "fantasy.pmtiles").write_bytes(b"x")


def test_counts_the_plans_finished_jobs(progress, tmp_path, capsys):
    bake(tmp_path / "maps" / "x" / "ink" / "ink-9-1-1")
    progress.main(plan(tmp_path, "x/ink/ink-9-1-1", "x/ink/ink-9-1-2"))
    out = capsys.readouterr().out
    assert "1/2 jobs done (50%)" in out and "last finished: x/ink/ink-9-1-1" in out


def test_a_job_outside_the_maps_directory_is_refused(progress, tmp_path):
    bake(tmp_path / "elsewhere")
    for job in ("../elsewhere", str(tmp_path / "elsewhere")):
        with pytest.raises(ValueError, match="outside"):
            progress.main(plan(tmp_path, job))
