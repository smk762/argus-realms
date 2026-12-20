"""Build the static map demo, Atlas (atlas.dragonhound.dev), from exported tiles.

    python scripts/build_static.py --tiles var/tiles-areas --out dist/static

Copies `site/` and each area's exported XYZ tiles (`python -m atlas_realms.tiles <maps>/areas/<area>
var/tiles-areas/<area>`, see `make static`) into one directory any static host can serve, writes
`tiles/areas.json` for the area switcher, renders `og.jpg` from the tiles, renders the imported argus-atlas docs into
`docs/index.html`, served at /docs/ (scripts/atlas_docs.py), and checks the Cloudflare Pages limits (25 MiB per file, 20,000 files). It
refuses tiles whose bakes record another argus-atlas commit than the docs. Nothing here runs the game: the solo arena
needs its server.

The CSP goes into `_headers`, hashing the inline `<style>`s (the vendored `site/vendor/dh/` stylesheets are inlined
into `index.html`); the page has no inline script (its logic is `site/app.js`), so a new third-party origin
needs a CSP change here. MapLibre comes from cdnjs with SRI hashes: bump the hash with the version. The docs page's
styles live in `site/docs/docs.css`, so it adds no CSP hash.
"""

import argparse
import base64
import hashlib
import json
import math
import re
import shutil
import sys
from pathlib import Path

from PIL import Image

import atlas_docs

ROOT = Path(__file__).resolve().parent.parent
MAX_FILE = 25 * 1024 * 1024
MAX_FILES = 20_000
OG_W, OG_H = 1200, 630

# Cloudflare Pages: real 404s for missing tiles (without a 404.html it serves index.html, which MapLibre
# would try to decode as a PNG), long cache on tiles, short on the page and manifest. Pages applies every rule that
# matches and joins repeated headers with a comma, so no two rules may both match one path: the long cache covers
# /tiles/<area>/... and the shared empty tile, never areas.json.
HEADERS = """/tiles/*/*
  Cache-Control: public, max-age=86400, stale-while-revalidate=604800
  Access-Control-Allow-Origin: *
/tiles/empty.png
  Cache-Control: public, max-age=86400, stale-while-revalidate=604800
  Access-Control-Allow-Origin: *
/tiles/areas.json
  Cache-Control: public, max-age=300
  Access-Control-Allow-Origin: *
/
  Cache-Control: public, max-age=300
"""

# MapLibre is pinned on cdnjs with SRI in site/index.html; the CSP allows exactly those two files. The basemap
# style, sprites, glyphs and vector tiles all come from tiles.openfreemap.org, and MapLibre runs its worker from a
# blob: URL. No Trusted Types: MapLibre's attribution control writes innerHTML.
MAPLIBRE = "https://cdnjs.cloudflare.com/ajax/libs/maplibre-gl/4.7.1/maplibre-gl"
BASEMAP = "https://tiles.openfreemap.org"
INLINE_STYLE = re.compile(r"<style\b[^>]*>(.*?)</style>", re.S | re.I)
INLINE_SCRIPT = re.compile(r"<script\b(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S | re.I)


# Every area with a bake plan (bakes/<id>.sh), in switcher order. `frame` is what the page fits on load: an island's
# outline extent (Natural Earth 10m, rounded outward), or for a 7x7 block its land chunks' extent; the tiles' own
# bounds include the chunks' sea around it. The build publishes the areas named by --areas (the Makefile's AREAS,
# what has been baked), so shipping a newly baked area is one word there.
#
# An area with `remote` is too big for Pages (Australia: ~62,000 tiles per style and layer). Its mosaics stay in R2
# and the tile Worker (deploy/tiles-worker) serves them; the page reads the area's manifest from there
# (atlas_realms.remote writes it), so a newly published layer shows without a rebuild. It has no export here.
REMOTE_TILES = "https://tiles.dragonhound.dev"
AREA_INFO = [
    {"id": "iceland", "label": "Iceland", "frame": [-24.55, 63.39, -13.49, 66.57]},
    {"id": "reunion", "label": "Réunion", "frame": [55.22, -21.38, 55.86, -20.86]},
    # The Realms arena's default map: Marlborough Sounds to the Wairarapa.
    {"id": "cook-strait", "label": "Cook Strait", "frame": [173.67, -42.3, 176.14, -40.44]},
    # Planned arena regions (bakes/<id>.sh at the docs' commit), not baked yet.
    {"id": "bonifacio", "label": "Strait of Bonifacio", "frame": [8.08, 40.44, 9.85, 42.3]},
    {"id": "seto", "label": "Seto Inland Sea", "frame": [132.18, 33.13, 134.65, 35.18]},
    {"id": "salish", "label": "Salish Sea", "frame": [-124.81, 47.51, -122.34, 49.16]},
    {"id": "cape", "label": "Cape Peninsula", "frame": [17.92, -34.89, 19.69, -33.13]},
    # The mainland and Tasmania (Natural Earth 10m, rounded outward). Baked by the GCP queue, not bakes/<id>.sh.
    {
        "id": "australia",
        "label": "Australia",
        "frame": [113.15, -43.65, 153.65, -10.65],
        "remote": f"{REMOTE_TILES}/aus",
    },
]
DEFAULT_AREAS = ("iceland", "reunion", "cook-strait", "australia")
AREAS = [a for a in AREA_INFO if a["id"] in DEFAULT_AREAS]


def select_areas(ids: list[str]) -> list[dict]:
    """The areas to publish, in switcher order; an id with no AREA_INFO entry is an error, not a skip."""
    known = {a["id"] for a in AREA_INFO}
    unknown = [i for i in ids if i not in known]
    if unknown:
        sys.exit(f"no AREA_INFO for {', '.join(unknown)}: add its label and frame to scripts/build_static.py")
    return [a for a in AREA_INFO if a["id"] in ids]


ATTRIBUTION = (
    'Painted by <a href="https://github.com/smk762/argus-atlas">argus-atlas</a> from '
    '<a href="https://spacedata.copernicus.eu/collections/copernicus-digital-elevation-model">Copernicus DEM GLO-30</a> '
    "© DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018, provided under COPERNICUS by the EU and ESA, "
    'and <a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>'
)


# "How it was made" deep-links each step to its section of the docs page (/docs/). The build checks every anchor exists, so a
# re-import that renames a heading fails here instead of leaving a dead link.
DOC_LINKS = {
    "dem": "cli-argus-atlas-dem",
    "osm": "cli-argus-atlas-osm",
    "chunk": "chunks-and-mosaic-one-chunk",
    "block": "chunks-and-mosaic-a-block-of-chunks",
    "labels": "chunks-and-mosaic-place-names",
    "mosaic": "cli-argus-atlas-mosaic",
    "gate": "alignment-gate",
    "cli": "cli",
    "overview": "overview",
}


def docs_links(anchors: set[str]) -> dict[str, str]:
    missing = sorted(a for a in DOC_LINKS.values() if a not in anchors)
    if missing:
        sys.exit(f"the docs page has no {', '.join('#' + a for a in missing)}: update DOC_LINKS after the docs import")
    return {k: f"{atlas_docs.PAGE_DIR}/#{a}" for k, a in DOC_LINKS.items()}


def docs_page() -> tuple[dict, str, dict[str, str]]:
    """The imported argus-atlas docs: their record, the docs page (vendored stylesheets inlined) and the step links."""
    try:
        record = atlas_docs.load_record()
        rendered = atlas_docs.render(record)
    except atlas_docs.DocsError as exc:
        sys.exit(str(exc))
    strip = (ROOT / "site" / "vendor" / "dh" / "dh-strip.html").read_text().strip()
    page = inline_shared_css(atlas_docs.page(record, rendered, strip))
    if INLINE_SCRIPT.search(page):
        sys.exit("the docs page has an inline <script>")
    return record, page, docs_links(rendered.anchors)


def _sha256(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


# Cloudflare Web Analytics is on for the zone: Cloudflare adds its beacon tag at the edge, and the tag
# loads this one script. It reports to this site's own /cdn-cgi/rum, so connect-src is unchanged.
BEACON = "https://static.cloudflareinsights.com"


_TAG = re.compile(r"<(script|link)\b[^>]*>", re.I | re.S)
_ATTR = re.compile(r"""([:\w-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))""", re.I)
_OFF_ORIGIN = re.compile(r"(https?:)?//")
_LOADS = {"stylesheet", "preload", "modulepreload"}
# A browser ignores an empty or malformed integrity value and loads the file unchecked.
_SRI = re.compile(r"sha(256|384|512)-[A-Za-z0-9+/]+={0,2}(\?\S*)?")


def _attrs(tag: str) -> dict[str, str]:
    return {
        m.group(1).lower(): next(g for g in m.group(2, 3, 4) if g is not None) for m in _ATTR.finditer(tag)
    }


def off_origin_without_integrity(html: str) -> list[str]:
    """CDN script and stylesheet tags with no usable integrity hash (missing, empty or malformed).

    `rel` may be double-quoted, single-quoted or bare, and a tag split over lines still counts. A preload or
    modulepreload of an off-origin URL is included; a preconnect is not.
    """
    missing = []
    for m in _TAG.finditer(html):
        tag = m.group(0)
        attrs = _attrs(tag)
        url = attrs.get("src") or attrs.get("href") or ""
        if not _OFF_ORIGIN.match(url):
            continue
        rels = set(attrs.get("rel", "").lower().split())
        loads = m.group(1).lower() == "script" or bool(rels & _LOADS)
        if loads and not any(_SRI.fullmatch(h) for h in attrs.get("integrity", "").split()):
            missing.append(tag)
    return missing


def security_headers(html: str, *others: str, tile_origins: tuple[str, ...] = ()) -> str:
    """Response headers for every path: a CSP that hashes the pages' inline <style>s (index.html, then any other page
    such as the docs page, whose inlined vendored stylesheets hash the same), plus the companion headers.
    `tile_origins` are the remote areas' tile servers, which the page fetches tiles, manifests and names from."""
    for i, page in enumerate((html, *others)):
        if INLINE_SCRIPT.search(page):
            name = "site/index.html" if i == 0 else f"page {i + 1} (the docs page)" if i == 1 else f"page {i + 1}"
            sys.exit(f"{name} has an inline <script>: move it into a .js file (the CSP allows no inline scripts)")
    hashes = [_sha256(body) for page in (html, *others) for body in INLINE_STYLE.findall(page)]
    styles = " ".join(dict.fromkeys(hashes))
    csp = "; ".join(
        [
            "default-src 'self'",
            f"script-src 'self' {BEACON} {MAPLIBRE}.js",
            f"style-src 'self' {MAPLIBRE}.css {styles}".strip(),
            f"img-src 'self' data: blob: {BASEMAP}",
            " ".join(["connect-src 'self'", BASEMAP, *dict.fromkeys(tile_origins)]),
            "worker-src blob:",
            "child-src blob:",
            "font-src 'self'",
            "object-src 'none'",
            "base-uri 'none'",
            "form-action 'none'",
            "frame-ancestors 'none'",
        ]
    )
    return f"""/*
  Content-Security-Policy: {csp}
  X-Frame-Options: DENY
  X-Content-Type-Options: nosniff
  Referrer-Policy: strict-origin-when-cross-origin
  Permissions-Policy: camera=(), geolocation=(), microphone=()
  Cross-Origin-Opener-Policy: same-origin
  Strict-Transport-Security: max-age=31536000
"""


# The vendored Dragonhound shared layer (site/vendor/dh, from dragonhound-site's scripts/sync-shared.mjs). Only the
# files the page loads are published (dh-theme.js); the stylesheets are inlined by inline_shared_css(), and the rest
# (README, manifest, the sync script, the strip source, its types and pasted HTML) stay in git.
SHARED_SKIP = ("README.md", "manifest.json", "sync-shared.mjs", "favicons", "dh-mark.svg")
SHARED_SKIP += ("dh-strip.html", "dh-strip.mjs", "dh-strip.d.mts")
SHARED_SKIP += ("dh-tokens.css", "dh-strip.css", "dh-badge.css")
SHARED_LINK = re.compile(r'<link rel="stylesheet" href="vendor/dh/(dh-[a-z]+\.css)">')


def inline_shared_css(html: str) -> str:
    """Swap the page's <link>s to the vendored stylesheets for <style> blocks with the same content: three fewer
    render-blocking requests on a page that is mostly a map. The CSP hashes them like the page's own <style>."""
    return SHARED_LINK.sub(lambda m: f"<style>{(ROOT / 'site' / 'vendor' / 'dh' / m[1]).read_text()}</style>", html)


SKIP_LINK = '<a class="skip" href="#panel">Skip to the map controls</a>'


def _strip_markup(html: str) -> str:
    return re.sub(r">\s+<", "><", re.sub(r"<!--.*?-->", "", html, flags=re.S)).strip()


def check_strip(html: str) -> None:
    """site/index.html carries dh-strip.html inline (no JS, no fetch), unedited, and marks Atlas current with
    data-dh-site="atlas" on <html> (dh-strip.css shows it, dh-theme.js adds aria-current). Fail the build if the
    pasted strip drifted from the vendored copy (generated from dh-strip.mjs) or the marker is missing."""
    want = SKIP_LINK + _strip_markup((ROOT / "site" / "vendor" / "dh" / "dh-strip.html").read_text())
    if want not in _strip_markup(html):
        sys.exit(
            "site/index.html: the demo strip differs from site/vendor/dh/dh-strip.html or does not follow the skip "
            "link; paste it again, unedited, right after the skip link"
        )
    if not re.search(r'<html\b[^>]*\sdata-dh-site="atlas"', html):
        sys.exit('site/index.html: <html> needs data-dh-site="atlas" to mark Atlas current in the strip')


def tile_xy(lon: float, lat: float, z: int) -> tuple[float, float]:
    n = 2**z
    x = (lon + 180) / 360 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return x, y


def render_og(tiles: Path, style: str, bounds: list[float], out: Path, z: int = 9) -> None:
    """Stitch one zoom of `style` and fit the whole of `bounds` into 1200x630, widening the shorter side.

    Where no tile is painted (all-sea chunks are not baked) the ground is the painting's own median edge colour,
    which is its sea, so the card shows no blocks of another colour."""
    w, s, e, n = bounds
    fx0, fy0 = tile_xy(w, n, z)
    fx1, fy1 = tile_xy(e, s, z)
    x0, y0, x1, y1 = int(fx0), int(fy0), int(fx1), int(fy1)
    canvas = Image.new("RGBA", ((x1 - x0 + 1) * 256, (y1 - y0 + 1) * 256), (0, 0, 0, 0))
    for x in range(x0, x1 + 1):
        for y in range(y0, y1 + 1):
            p = tiles / style / str(z) / str(x) / f"{y}.png"
            if p.exists():
                with Image.open(p) as im:
                    canvas.paste(im.convert("RGBA"), ((x - x0) * 256, (y - y0) * 256))
    px = canvas.load()
    edge = [px[i, j] for i in range(0, canvas.width, 4) for j in (0, canvas.height - 1)]
    edge += [px[i, j] for j in range(0, canvas.height, 4) for i in (0, canvas.width - 1)]
    edge = [p[:3] for p in edge if p[3] == 255] or [(226, 214, 186)]
    ground = tuple(sorted(c[k] for c in edge)[len(edge) // 2] for k in range(3))
    # The frame in canvas pixels, grown by 3% and then to the card's aspect ratio around its centre.
    cx, cy = ((fx0 + fx1) / 2 - x0) * 256, ((fy0 + fy1) / 2 - y0) * 256
    fw, fh = (fx1 - fx0) * 256 * 1.03, (fy1 - fy0) * 256 * 1.03
    fw, fh = max(fw, fh * OG_W / OG_H), max(fh, fw * OG_H / OG_W)
    left, top = round(cx - fw / 2), round(cy - fh / 2)
    card = Image.new("RGB", (round(fw), round(fh)), ground)
    card.paste(canvas, (-left, -top), canvas)
    card.resize((OG_W, OG_H), Image.LANCZOS).save(out, "JPEG", quality=85, optimize=True)


def copy_mask(area: str, dest: Path, have: list[str]) -> str | None:
    """Copy the area's sea mask (data/masks, made by scripts/sea_mask.py) next to its tiles, named by its content
    hash so a new mask is fetched at once. Skipped, with a warning, if it was made for a different set of tiles."""
    src = ROOT / "data" / "masks"
    meta, png = src / f"{area}.json", src / f"{area}.png"
    if not (meta.exists() and png.exists()):
        print(f"warning: no sea mask for {area}; its painted chunks show whole (uv run scripts/sea_mask.py)")
        return None
    m = json.loads(meta.read_text())
    if m.get("tiles") != len(have) or not set(m["clear"] + m["full"]) <= set(have):
        print(f"warning: the sea mask for {area} was made for other tiles; rerun scripts/sea_mask.py")
        return None
    tag = hashlib.sha256(meta.read_bytes() + png.read_bytes()).hexdigest()[:10]
    shutil.copy2(meta, dest / f"mask-{tag}.json")
    shutil.copy2(png, dest / f"mask-{tag}.png")
    return f"tiles/{area}/mask-{tag}"


def check_limits(out: Path) -> tuple[int, int]:
    files = [p for p in out.rglob("*") if p.is_file()]
    big = [p for p in files if p.stat().st_size > MAX_FILE]
    if big:
        sys.exit(f"over 25 MiB (needs object storage): {', '.join(str(p) for p in big)}")
    if len(files) > MAX_FILES:
        sys.exit(f"{len(files)} files, over the Pages limit of {MAX_FILES}")
    return len(files), sum(p.stat().st_size for p in files)


def public_bakes(manifest: dict) -> dict[str, dict | None]:
    """Each public style's bake summary (from the export), by style name."""
    return {st["name"]: st.get("bake") for st in manifest["styles"] if not st.get("patron_only")}


def check_sync(tiles: Path, record: dict, areas: list[dict]) -> None:
    """The docs must be the ones of the build that baked these tiles (argus-studio#169). Checked for every area
    before anything is written, so a refused build leaves the last good dist/ alone."""
    if not areas:
        sys.exit("no areas to publish")
    builds = {}
    for area in areas:
        if area.get("remote"):
            continue  # its bake record is in its own manifest, read by the page (see remote_entry)
        manifest_path = tiles / area["id"] / "manifest.json"
        if not manifest_path.exists():
            sys.exit(f"{manifest_path} not found: export the area's tiles first (make static)")
        bakes = public_bakes(json.loads(manifest_path.read_text()))
        if not bakes:
            sys.exit(f"{area['id']}: no public styles to publish (every bake is patron-only)")
        for name, b in bakes.items():
            seen = (b or {}).get("atlas") or []
            if not seen or b.get("unrecorded"):
                seen = [*seen, {}]  # a chunk with no recorded build can't be shown to match the docs
            builds[f"{area['id']}/{name}"] = seen
    try:
        atlas_docs.check_bakes(record, builds)
    except atlas_docs.DocsError as exc:
        sys.exit(str(exc))


def origin(url: str) -> str:
    # https only, except a local Worker (wrangler dev) for a preview build (--remote-tiles).
    m = re.match(r"(?:https://[a-z0-9.-]+|http://(?:127\.0\.0\.1|localhost))(?::\d+)?(?=/|$)", url)
    if not m:
        sys.exit(f"remote tiles must be served over https: {url}")
    return m.group(0)


def remote_entry(area: dict, record: dict, links: dict[str, str]) -> dict:
    """areas.json for an R2 area: where its manifest is. Styles, zooms, bounds, names and how each style was painted
    come from that manifest at run time (site/app.js), so layers published after this build show without one.
    Not checked against the docs' build (check_sync): the page names the build each style was baked with."""
    origin(area["remote"])
    return {
        **area,
        "attribution": ATTRIBUTION,
        "atlas": {k: record["atlas"][k] for k in ("version", "commit")},
        "docs": links,
    }


def build(tiles: Path, out: Path, areas: list[dict] | None = None) -> None:
    areas = AREAS if areas is None else areas
    check_strip((ROOT / "site" / "index.html").read_text())
    record, docs_html, links = docs_page()
    check_sync(tiles, record, areas)
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(
        ROOT / "site", out, ignore=lambda d, names: [n for n in names if d.endswith("dh") and n in SHARED_SKIP]
    )
    listing = []
    for area in areas:
        if area.get("remote"):
            listing.append(remote_entry(area, record, links))
            continue
        src = tiles / area["id"]
        manifest_path = src / "manifest.json"
        if not manifest_path.exists():
            sys.exit(f"{manifest_path} not found: export the area's tiles first (make static)")
        manifest = json.loads(manifest_path.read_text())
        bakes = public_bakes(manifest)
        public = list(bakes)
        if not public:
            sys.exit(f"{area['id']}: no public style exported")
        have_all: set[str] = set()  # every public style's tiles: what the sea mask must have been made for
        for name in public:
            shutil.copytree(src / name, out / "tiles" / area["id"] / name)
            # The block is not a rectangle of land: list the tiles that exist so the page asks for no others.
            have = sorted(str(t.relative_to(src / name).with_suffix("")) for t in (src / name).rglob("*.png"))
            (out / "tiles" / area["id"] / name / "index.json").write_text(json.dumps(have, separators=(",", ":")))
            have_all.update(have)
        # Place names: the export merges every chunk's `argus-atlas labels` output into one GeoJSON per area.
        labels = None
        if manifest.get("labels_url"):
            shutil.copy2(src / "labels.geojson", out / "tiles" / area["id"] / "labels.geojson")
            labels = f"tiles/{area['id']}/labels.geojson"
        mask = copy_mask(area["id"], out / "tiles" / area["id"], sorted(have_all))
        listing.append(
            {
                **area,
                "styles": public,
                "minzoom": manifest["minzoom"],
                "chunk_zoom": manifest["chunk_zoom"],
                "maxzoom": manifest["maxzoom"],
                "bounds": manifest["bounds"],
                "labels": labels,
                "mask": mask,
                # Cache-busting key for the tile tree (see site/app.js): changes with every export.
                "version": manifest["generated_at"],
                "attribution": ATTRIBUTION,
                # How each style was painted (from its chunks' job.json) and where each step is documented.
                "bake": bakes,
                "atlas": {k: record["atlas"][k] for k in ("version", "commit")},
                "docs": links,
            }
        )
    (out / "tiles" / "areas.json").write_text(json.dumps(listing, indent=1, ensure_ascii=False))
    Image.new("RGBA", (256, 256), (0, 0, 0, 0)).save(out / "tiles" / "empty.png", optimize=True)
    (out / "404.html").write_text("<!doctype html><title>Not found</title><p>Not found.</p>\n")
    page = inline_shared_css((ROOT / "site" / "index.html").read_text())
    (out / "index.html").write_text(page)
    docs_dir = out / atlas_docs.PAGE_DIR  # site/docs/ (docs.css) is already copied
    (docs_dir / "index.html").write_text(docs_html)
    (docs_dir / atlas_docs.IMG_DIR).mkdir(parents=True, exist_ok=True)
    for entry in record["files"].values():
        if entry["as"].startswith("img/"):
            shutil.copy2(atlas_docs.VENDOR / entry["as"], docs_dir / atlas_docs.IMG_DIR / Path(entry["as"]).name)
    origins = tuple(origin(a["remote"]) for a in listing if a.get("remote"))
    (out / "_headers").write_text(HEADERS + security_headers(page, docs_html, tile_origins=origins))
    local = [a for a in listing if not a.get("remote")]
    if not local:
        sys.exit("no exported area: the og.jpg card is rendered from one")
    first = next((a for a in local if a.get("styles")), None)
    if first is None:
        sys.exit("no exported area with a public style: the og.jpg card is rendered from one")
    render_og(tiles / first["id"], first["styles"][0], first["frame"], out / "og.jpg", z=first["chunk_zoom"] + 1)
    count, size = check_limits(out)
    print(f"{out}: {count} files, {size / 1024 / 1024:.1f} MiB, areas {', '.join(a['id'] for a in listing)}")


def check() -> None:
    """The build's page checks without the tiles (they are baked on a GPU host and are not in git)."""
    html = (ROOT / "site" / "index.html").read_text()
    check_strip(html)
    page = inline_shared_css(html)
    if SHARED_LINK.search(page):
        sys.exit("site/index.html: a vendored stylesheet link was not inlined")
    record, docs_html, _ = docs_page()
    if SHARED_LINK.search(docs_html):
        sys.exit("the docs page: a vendored stylesheet link was not inlined")
    # The docs page adds no inline style of its own: the same hashes as index.html, so the CSP is unchanged by it.
    if security_headers(page, docs_html) != security_headers(page):
        sys.exit("the docs page adds an inline <style> index.html doesn't have: put it in site/docs/docs.css")
    a = record["atlas"]
    print(f"site/: strip, marker, inline styles and CSP ok; argus-atlas docs {a['version']} at {a['commit'][:7]} ok")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--tiles", type=Path, default=ROOT / "var" / "tiles-areas", help="Exported tiles, one dir per area")
    p.add_argument("--out", type=Path, default=ROOT / "dist" / "static")
    p.add_argument(
        "--areas",
        default=" ".join(DEFAULT_AREAS),
        help="Space- or comma-separated area ids to publish (the Makefile's AREAS); each needs its export and AREA_INFO",
    )
    p.add_argument(
        "--remote-tiles",
        default=REMOTE_TILES,
        help=f"The tile Worker the remote areas are served from (default {REMOTE_TILES}); "
        "http://127.0.0.1:8787 for a local `wrangler dev`",
    )
    p.add_argument(
        "--check",
        action="store_true",
        help="Only check site/ (pasted strip, <html> marker, no inline scripts, CSP renders) and the imported "
        "argus-atlas docs (record, opsec, render, anchors); needs no tiles. For CI.",
    )
    a = p.parse_args()
    if a.check:
        check()
        return
    areas = select_areas([i for i in a.areas.replace(",", " ").split() if i])
    for area in areas:
        if area.get("remote"):
            area["remote"] = area["remote"].replace(REMOTE_TILES, a.remote_tiles.rstrip("/"), 1)
    build(a.tiles, a.out, areas)


if __name__ == "__main__":
    main()
