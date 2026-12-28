"""Publish the manifest of an area whose tiles stay in object storage (an R2 area), for Atlas.

    python -m atlas_realms.remote aus --remote r2:argus-realms-maps

An area too big for Cloudflare Pages (Australia: ~62,000 tiles per style and layer) keeps its mosaics in R2, as
`argus-atlas mosaic` writes them: `<area>/mosaic/<layer>-<style>.pmtiles`, each with a `.json` sidecar and a
`.labels.geojson`. The tile Worker (deploy/tiles-worker) serves them as z/x/y PNGs. This writes the two files the
page reads beside them, `<area>/mosaic/manifest.json` and `<area>/mosaic/labels.geojson`:

- the manifest: the area's styles, and per style the layers it has so far (zooms, bounds and a version that changes
  with every re-published archive), plus how each style was painted (`bake`, the same summary `atlas_realms.tiles`
  gives an exported area, from every chunk's `job.json`).
- the place names of every layer, merged (each chunk labels only its own tile; the same name from two styles'
  sidecars is kept once).

Run it after any mosaic is published; a layer still being baked shows what it has so far. The chunks' `job.json`
files are cached under `--cache`, so a later run fetches only the new ones. Uses `rclone` (any rclone remote, or a
local directory in tests).
"""

import argparse
import json
import math
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

LAYERS = ("coast", "inland")  # top first: the page (site/app.js, addStyle) puts each under the one before
RCLONE_TIMEOUT = 600  # a stalled remote or a password prompt must not hang the publish


def _rclone(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["rclone", *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=RCLONE_TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def _bounds(b) -> list[float]:
    return [float(v) for v in (b.split(",") if isinstance(b, str) else b)]


def _union(boxes: list[list[float]]) -> list[float]:
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def parse_name(name: str) -> tuple[str, str] | None:
    """`coast-tolkien.json` -> ("coast", "tolkien"); None for anything that isn't a layer's sidecar."""
    if not name.endswith(".json") or name.count(".") != 1:
        return None
    layer, _, style = name.removesuffix(".json").partition("-")
    return (layer, style) if layer in LAYERS and style.isalpha() else None


def build_manifest(area: str, sidecars: dict[tuple[str, str], dict], jobs: dict[str, list[dict]]) -> dict:
    """The page's manifest from each (layer, style) sidecar and every style's chunk jobs (all layers)."""
    if not sidecars:
        raise ValueError(f"{area}: no mosaics published")
    styles: dict[str, dict] = {}
    for (layer, style), sc in sorted(sidecars.items(), key=lambda kv: (kv[0][1], LAYERS.index(kv[0][0]))):
        entry = styles.setdefault(style, {"name": style, "layers": []})
        entry["layers"].append(
            {
                "layer": layer,
                "minzoom": sc["min_zoom"],
                "maxzoom": sc["max_zoom"],
                "chunk_zoom": sc["chunk_min_zoom"],
                "bounds": _bounds(sc["bounds"]),
                "chunks": len(sc.get("chunks") or []),
                # The archive's own hash: it changes with every re-published mosaic, so it busts the edge cache. Without
                # one, the whole timestamp: cut to 16 characters it would lose the seconds.
                "version": (sc.get("sha256") or "")[:16] or sc["created_at"],
            }
        )
    from atlas_realms.tiles import bake_summary

    for name, entry in styles.items():
        entry["bake"] = bake_summary(jobs.get(name, []))
    layers = [ly for s in styles.values() for ly in s["layers"]]
    return {
        "area": area,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "styles": list(styles.values()),
        "minzoom": min(ly["minzoom"] for ly in layers),
        "maxzoom": max(ly["maxzoom"] for ly in layers),
        # Place-name tiers come in relative to this: the finest layer's chunk zoom.
        "chunk_zoom": max(ly["chunk_zoom"] for ly in layers),
        "bounds": _union([ly["bounds"] for ly in layers]),
    }


def merge_labels(collections: list[dict]) -> dict:
    """One FeatureCollection from several: a name at the same point (to ~1 m) is kept once.

    Only Points are labels. A line, a polygon, or a feature with no coordinates is skipped, so one bad
    geometry does not abort the merge. Missing or null properties are an empty dict.
    """
    seen, features = set(), []
    for fc in collections:
        if not isinstance(fc, dict):
            continue
        for f in fc.get("features") or []:
            if not isinstance(f, dict):
                continue
            geom = f.get("geometry") or {}
            if not isinstance(geom, dict):
                continue
            coords = geom.get("coordinates") if geom.get("type") == "Point" else None
            if not isinstance(coords, list) or len(coords) < 2 or isinstance(coords[0], list | tuple):
                continue
            try:
                lon, lat = float(coords[0]), float(coords[1])
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(lon) and math.isfinite(lat)):
                continue
            props = f.get("properties") or {}
            if not isinstance(props, dict):
                props = {}
            name = props.get("name")
            if not isinstance(name, str | int | float | type(None)):
                name = json.dumps(name, sort_keys=True)
            key = (name, round(lon, 5), round(lat, 5))
            if key not in seen:
                seen.add(key)
                features.append({**f, "properties": props})
    return {"type": "FeatureCollection", "features": features}


def publish(area: str, remote: str, cache: Path, dry_run: bool = False) -> dict:
    base = f"{remote.rstrip('/')}/{area}"
    names = _rclone("lsf", "--files-only", f"{base}/mosaic").stdout.split()
    keys = [k for n in names if (k := parse_name(n))]
    sidecars = {k: json.loads(_rclone("cat", f"{base}/mosaic/{k[0]}-{k[1]}.json").stdout) for k in keys}
    jobs: dict[str, list[dict]] = {}
    for layer, style in sorted(sidecars):
        # Area is the operator's; parse_name held the rest.
        local = cache / area / layer / style  # nosemgrep: inter-path-join
        local.mkdir(parents=True, exist_ok=True)
        # Only job.json, one per chunk; unchanged ones are skipped by rclone's size/modtime check.
        _rclone("copy", "--include", "/*/job.json", "--transfers", "32", f"{base}/{layer}/{style}", str(local))
        listed = {c["job_id"] for c in sidecars[(layer, style)].get("chunks") or []}
        for p in sorted(local.glob("*/job.json")):
            if p.parent.name in listed:  # the chunks this mosaic holds, not ones published since
                jobs.setdefault(style, []).append(json.loads(p.read_text()))
    manifest = build_manifest(area, sidecars, jobs)
    labels = merge_labels(
        [
            json.loads(_rclone("cat", f"{base}/mosaic/{layer}-{style}.labels.geojson").stdout)
            for layer, style in sorted(sidecars)
            if f"{layer}-{style}.labels.geojson" in names
        ]
    )
    out = cache / area / "publish"
    out.mkdir(parents=True, exist_ok=True)
    (out / "labels.geojson").write_text(json.dumps(labels, separators=(",", ":"), ensure_ascii=False))
    manifest["labels"] = len(labels["features"])
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False))
    if not dry_run:
        # Labels first: the manifest is what tells the page there is something new.
        _rclone("copyto", str(out / "labels.geojson"), f"{base}/mosaic/labels.geojson")
        _rclone("copyto", str(out / "manifest.json"), f"{base}/mosaic/manifest.json")
    return manifest


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("area", help="The area's prefix in the bucket, e.g. aus")
    p.add_argument("--remote", required=True, help="rclone path of the bucket, e.g. r2:argus-realms-maps")
    p.add_argument("--cache", type=Path, default=Path("var/remote"), help="Where chunk job.json files are cached")
    p.add_argument("--dry-run", action="store_true", help="Write the files under --cache but upload nothing")
    a = p.parse_args()
    try:
        m = publish(a.area, a.remote, a.cache, a.dry_run)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError) as exc:
        sys.exit(f"{a.area}: {exc}" + (f"\n{exc.stderr}" if getattr(exc, "stderr", None) else ""))
    for s in m["styles"]:
        layers = ", ".join(f"{ly['layer']} {ly['chunks']}" for ly in s["layers"])
        print(f"{a.area}/{s['name']}: {layers} chunk(s); {s['bake']['chunks']} bake record(s)")
    print(f"{a.area}: {m['labels']} place names{' (dry run, nothing uploaded)' if a.dry_run else ', published'}")


if __name__ == "__main__":
    main()
