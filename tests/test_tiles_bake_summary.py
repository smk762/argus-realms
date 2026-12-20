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


def test_a_bool_seed_is_not_a_seed():
    jobs = [
        {"chunk": {"z": 10, "x": x, "y": 1}, "bake": {"params": {"seed": seed}}} for x, seed in enumerate((True, 7, 9))
    ]
    assert bake_summary(jobs)["seeds"] == [7, 9]
    assert bake_summary(jobs[:1])["seeds"] is None


def test_the_chunk_geometry_comes_only_from_baked_jobs():
    jobs = [
        {"chunk": {"z": 9, "size": 512, "margin": 8, "x": 1, "y": 1}},  # planned, never painted
        {"chunk": {"z": 10, "size": 256, "margin": 4, "x": 2, "y": 1}, "bake": {"params": {}}},
    ]
    s = bake_summary(jobs)
    assert s["chunks"] == 1
    assert s["chunk"] == {"zoom": [10], "size": [256], "margin": [4]}


def test_a_bake_without_generator_info_is_not_a_phantom_build():
    jobs = [
        {"chunk": {"z": 10, "x": 1, "y": 1}, "bake": {"params": {}}},
        {"chunk": {"z": 10, "x": 2, "y": 1}, "bake": {"params": {}}, "generator": {"version": "0.4.1", "commit": "b"}},
    ]
    assert bake_summary(jobs)["atlas"] == [{"version": "0.4.1", "commit": "b"}]
    assert bake_summary(jobs[:1])["atlas"] == []


def test_chunks_without_a_recorded_build_are_counted():
    known = {"bake": {"params": {}}, "generator": {"version": "0.4.1", "commit": "b"}}
    assert bake_summary([{"bake": {"params": {}}}, known])["unrecorded"] == 1
    assert bake_summary([known, {"generator": None}])["unrecorded"] == 0  # the second was never painted
