"""bake_summary reads each chunk's own job.json: a chunk built but not painted (no `bake`) must not shift the rest."""

from atlas_realms.tiles import bake_summary


def test_a_job_without_a_bake_does_not_pair_the_next_bake_with_the_wrong_generator():
    jobs = [
        {"chunk": {"z": 10, "x": 1, "y": 1}, "generator": {"version": "0.3.0", "commit": None}},  # built, not painted
        {"chunk": {"z": 10, "x": 2, "y": 1}, "bake": {"params": {}}, "generator": {"version": "0.4.1", "commit": "b"}},
    ]
    s = bake_summary(jobs)
    assert s["chunks"] == 1
    assert s["atlas"] == [{"version": "0.4.1", "commit": "b"}]
