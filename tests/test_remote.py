"""The R2 area manifest (atlas_realms.remote): what the Atlas page reads for an area served by the tile Worker."""

import re
import subprocess
from pathlib import Path

import pytest

from atlas_realms.remote import _rclone, build_manifest, merge_labels, parse_name


def sidecar(bounds, minz=4, maxz=13, cz=11, n=2, sha="a" * 64):
    return {
        "bounds": bounds,
        "min_zoom": minz,
        "max_zoom": maxz,
        "chunk_min_zoom": cz,
        "created_at": "2026-12-08T18:34:15+00:00",
        "sha256": sha,
        "chunks": [{"job_id": f"j{i}"} for i in range(n)],
    }


def job(seed, z=11):
    return {
        "chunk": {"z": z, "size": 1024, "margin": 128},
        "bake": {"params": {"recipe": "tolkien", "seed": seed}, "aligned": True},
        "sources": [{"key": "copernicus-glo30"}],
    }


@pytest.mark.parametrize(
    ("name", "want"),
    [
        ("coast-tolkien.json", ("coast", "tolkien")),
        ("inland-pixel.json", ("inland", "pixel")),
        ("coast-tolkien.labels.geojson", None),
        ("coast-tolkien.pmtiles", None),
        ("manifest.json", None),
        ("other-tolkien.json", None),
        ("coast-tolk-ien.json", None),
    ],
)
def test_only_layer_sidecars_are_read(name, want):
    assert parse_name(name) == want


def test_manifest_lists_each_styles_layers_coast_first():
    m = build_manifest(
        "aus",
        {
            ("inland", "tolkien"): sidecar("120,-30,140,-20", maxz=11, cz=9, n=1, sha="b" * 64),
            ("coast", "tolkien"): sidecar("112,-43,153,-8"),
            ("coast", "cyberpunk"): sidecar("112,-43,153,-8"),
        },
        {"tolkien": [job(1), job(9, z=9)], "cyberpunk": [job(5)]},
    )
    assert [s["name"] for s in m["styles"]] == ["cyberpunk", "tolkien"]
    tolkien = m["styles"][1]
    assert [ly["layer"] for ly in tolkien["layers"]] == ["coast", "inland"]
    assert tolkien["layers"][1] == {
        "layer": "inland",
        "minzoom": 4,
        "maxzoom": 11,
        "chunk_zoom": 9,
        "bounds": [120.0, -30.0, 140.0, -20.0],
        "chunks": 1,
        "version": "b" * 16,
    }
    assert tolkien["bake"]["seeds"] == [1, 9]
    assert sorted(tolkien["bake"]["chunk"]["zoom"]) == [9, 11]
    assert (m["minzoom"], m["maxzoom"], m["chunk_zoom"]) == (4, 13, 11)
    assert m["bounds"] == [112.0, -43.0, 153.0, -8.0]


def test_without_a_hash_two_publishes_in_one_minute_get_different_versions():
    def version(created_at):
        sc = {**sidecar("1,2,3,4", sha=None), "created_at": created_at}
        return build_manifest("aus", {("coast", "tolkien"): sc}, {})["styles"][0]["layers"][0]["version"]

    assert version("2026-12-08T18:34:15+00:00") != version("2026-12-08T18:34:52+00:00")


def test_chunk_zoom_is_the_finest_layer_not_the_coast():
    m = build_manifest(
        "aus",
        {
            ("coast", "tolkien"): sidecar("1,2,3,4", cz=8),
            ("inland", "tolkien"): sidecar("1,2,3,4", cz=12),
        },
        {},
    )
    assert m["chunk_zoom"] == 12


def test_inland_alone_takes_its_own_chunk_zoom():
    m = build_manifest("aus", {("inland", "tolkien"): sidecar([1, 2, 3, 4], maxz=11, cz=9)}, {})
    assert m["chunk_zoom"] == 9
    assert m["styles"][0]["bake"]["chunks"] == 0


def test_no_mosaics_is_an_error():
    with pytest.raises(ValueError, match="no mosaics"):
        build_manifest("aus", {}, {})


def test_labels_merge_keeps_a_name_once():
    def fc(*pts):
        return {
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature", "properties": {"name": n}, "geometry": {"type": "Point", "coordinates": c}}
                for n, c in pts
            ],
        }

    merged = merge_labels(
        [
            fc(("Denham", [113.5372233, -25.9280964])),
            fc(("Denham", [113.5372234, -25.9280964]), ("Exmouth", [114, -22])),
        ]
    )
    assert [f["properties"]["name"] for f in merged["features"]] == ["Denham", "Exmouth"]


def test_labels_merge_skips_a_non_point_and_reads_null_properties():
    try:
        merged = merge_labels(
            [
                {
                    "features": [
                        {"properties": None, "geometry": {"type": "Point", "coordinates": [1.0, 2.0]}},
                        {
                            "properties": {"name": "Road"},
                            "geometry": {"type": "LineString", "coordinates": [[1.0, 2.0], [3.0, 4.0]]},
                        },
                        {"properties": {"name": "Bay"}, "geometry": {"type": "Point", "coordinates": [5.0, 6.0, 0]}},
                    ]
                }
            ]
        )
    except (AttributeError, TypeError, KeyError) as exc:
        pytest.fail(f"labels merge breaks on a non-point or null properties: {exc}")
    assert [(f["properties"].get("name"), f["geometry"]["type"]) for f in merged["features"]] == [
        (None, "Point"),
        ("Bay", "Point"),
    ]


def test_rclone_times_out_and_cannot_wait_on_a_prompt(monkeypatch):
    seen = {}

    def run(cmd, **kw):
        seen.update(kw)
        if "timeout" not in kw:
            raise AssertionError("rclone waits forever")
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr("atlas_realms.remote.subprocess.run", run)
    with pytest.raises(subprocess.TimeoutExpired):
        _rclone("lsf", "remote:bucket")
    assert seen["timeout"] == 600
    assert seen["stdin"] is subprocess.DEVNULL


def _markdown_section(text, heading):
    """Text from a heading line up to, but not including, the next heading of the same or higher level."""
    # A heading given with its trailing space ("## 9. ") is a prefix; any other must be the whole line.
    whole = "" if heading.endswith(" ") else r"(?=\n|\Z)"
    # A `#` line inside a fenced code block is not a heading: blank the fences, keeping every offset.
    fenced = r"^ {0,3}(`{3,}|~{3,}).*?(?:^ {0,3}\1[`~]*[ \t]*$|\Z)"
    prose = re.sub(fenced, lambda m: re.sub(r"[^\n]", " ", m[0]), text, flags=re.M | re.S)
    found = re.search(rf"^{re.escape(heading)}{whole}", prose, re.M)
    if found is None:
        raise ValueError(f"no heading {heading!r}")
    level = len(heading) - len(heading.lstrip("#"))
    following = re.compile(rf"\n#{{1,{level}}} ").search(prose, found.end())
    return text[found.start() : following.start() if following else len(text)]


def test_a_markdown_section_keeps_its_subsections_and_matches_a_whole_heading():
    text = "intro\n# Title\na\n## Foobar\nb\n## Foo\nc\n### Deep\nd\n# Next\ne\n"
    assert _markdown_section(text, "# Title") == "# Title\na\n## Foobar\nb\n## Foo\nc\n### Deep\nd"
    assert _markdown_section(text, "## Foo") == "## Foo\nc\n### Deep\nd"


@pytest.mark.parametrize("fence", ["```", "~~~~"])
def test_a_markdown_section_reads_past_a_comment_in_a_code_block(fence):
    code = f"{fence}sh\n# a comment\n## Foo\n{fence}\n"
    text = f"{code}## Foo\n{code}after\n## Next\n"
    assert _markdown_section(text, "## Foo") == f"## Foo\n{code}after"


def test_the_deploy_docs_record_the_version_query():
    # docs/deploy.md section 9, not the ADR: an accepted ADR only changes its status.
    text = Path(__file__).resolve().parents[1].joinpath("docs/deploy.md").read_text()
    section = _markdown_section(text, "## 9. ")
    assert section.startswith("## 9. ")
    assert "\n## " not in section and "\n# " not in section
    assert "?v=" in section and "cacheUrl" in section


def test_labels_merge_keeps_a_name_that_is_a_list_or_an_object_once():
    def feature(name):
        return {"properties": {"name": name}, "geometry": {"type": "Point", "coordinates": [1.0, 2.0]}}

    names = [["Aoraki", "Mount Cook"], {"en": "Mount Cook", "mi": "Aoraki"}]
    merged = merge_labels([{"features": [feature(n) for n in [*names, *names, "Bay"]]}])
    assert [f["properties"]["name"] for f in merged["features"]] == [*names, "Bay"]


def test_labels_merge_skips_non_finite_coordinates():
    bad = [
        {"properties": {"name": "NaN"}, "geometry": {"type": "Point", "coordinates": [float("nan"), 1.0]}},
        {"properties": {"name": "NaN"}, "geometry": {"type": "Point", "coordinates": ["NaN", 1.0]}},
        {"properties": {"name": "Inf"}, "geometry": {"type": "Point", "coordinates": [float("inf"), 1.0]}},
        {"properties": {"name": "NegInf"}, "geometry": {"type": "Point", "coordinates": [1.0, float("-inf")]}},
    ]
    good = {"properties": {"name": "Wellington"}, "geometry": {"type": "Point", "coordinates": [174.777, -41.289]}}
    merged = merge_labels([{"features": [*bad, good]}])
    assert [f["properties"]["name"] for f in merged["features"]] == ["Wellington"]
