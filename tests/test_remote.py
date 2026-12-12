"""The R2 area manifest (atlas_realms.remote): what the Atlas page reads for an area served by the tile Worker."""

import pytest

from atlas_realms.remote import build_manifest, merge_labels, parse_name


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
