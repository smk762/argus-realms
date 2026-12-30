"""Build the browser arena into arena/dist: a static site, no server.

    uv run --no-sync python arena/build.py                      # placeholder basemap (no painted tiles)
    uv run --no-sync python arena/build.py --tiles              # with each region's painted tiles, where present
    uv run --no-sync python arena/build.py --check              # page checks only (CI): strip, marker, CSP

What goes in:
- the page (arena/src), with the Dragonhound shared layer copied from site/vendor/dh (one vendored copy in git);
- Pyodide (from node_modules/pyodide, pinned in package.json) and the wheels the rules need (h3, pydantic and their
  dependencies), downloaded once into arena/.cache and checked against the sha256 in Pyodide's lock file;
- the game's Python as one zip: atlas_realms from src/, arena_bridge, and the pure-Python parts of argus-atlas and
  structlog from this environment (so the browser runs the versions the tests ran);
- the regions (arena/regions.json): per region a manifest (regions/<id>.json, from arena/world/<id>.json), its mist
  (fog-<id>.webp) and, with --tiles, the painted tiles from the region's `tiles` export as plain XYZ folders of WebP
  q88 files (tiles/<id>/<style>/<z>/<x>/<y>.webp; tiles_webp.py, cached in arena/.cache/tiles), with the block's
  open sea painted in (sea_fill.py). Plain files on purpose: Pages doesn't serve HTTP range requests (no PMTiles).
  A region without its tiles here gets the placeholder basemap;
- the optional chat (chat/, issue #59): the page's actions and network from arena/src/chat, the agent runtime from
  arena/vendor/agentify-website (pinned; `scripts/vendor_agentify.py check`), and the network built and checked by
  that runtime's own build_network.mjs (needs node). Nothing in it loads until the player opens the chat;
- _headers with the CSP and cache rules for Cloudflare Pages.

Needs the project venv (`make install`) and `npm ci` in arena/.
"""

import argparse
import base64
import hashlib
import importlib.util
import json
import re
import shutil
import sys
import urllib.parse
import urllib.request
import zipfile
from html.parser import HTMLParser
from pathlib import Path

from argus_cortex.fs import PathRefused, safe_join, safe_name

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
ROOT = HERE.parent
SRC = HERE / "src"
DH = ROOT / "site" / "vendor" / "dh"
PYODIDE = HERE / "node_modules" / "pyodide"
CACHE = HERE / ".cache" / "wheels"
PYODIDE_CORE = ("pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json")
PACKAGES = ("h3", "pydantic")  # loadPackage() pulls their dependencies from the lock file
# Styles whose painted open sea is too busy for sea_fill's colour match (cyberpunk: rain and circuit lines). Their
# painted sea fades into the fill a few km offshore, by Atlas's sea mask (data/masks/<region>.png), where there is one.
MASKED_SEA = {"cyberpunk", "minecraft"}
TILE_QUALITY = 88  # WebP quality for the painted tiles (DESIGN.md: q80-q92 and AVIF compared)
DH_FILES = ("dh-theme.js", "dh-tokens.css", "dh-strip.css", "dh-badge.css")
# argus-atlas parts the browser never imports (servers, CLI, model backends, templates).
ATLAS_SKIP = ("server", "backends", "templates", "cli.py", "__pycache__")

MAPLIBRE = "https://cdnjs.cloudflare.com/ajax/libs/maplibre-gl/4.7.1/maplibre-gl"
BASEMAP = "https://tiles.openfreemap.org"
AGENTIFY = HERE / "vendor" / "agentify-website"
# The chat's LLM providers: the ones the runtime's settings panel offers (runtime/ui.js, openrouter-connect.js,
# otari-connect.js). The player's browser calls them directly with the player's own key; nothing else is added, and no
# third-party script, since any script on this origin could read the key.
LLM_PROVIDERS = (
    "https://openrouter.ai",
    "https://otari.ai",
    "https://api.otari.ai",
    "https://eu.api.otari.ai",
    "https://api.openai.com",
    "https://api.anthropic.com",
    "https://generativelanguage.googleapis.com",
    "https://api.groq.com",
)


# -- page checks ---------------------------------------------------------------------------------


def _strip_markup(html: str) -> str:
    return re.sub(r">\s+<", "><", re.sub(r"<!--.*?-->", "", html, flags=re.S)).strip()


class _InlineScripts(HTMLParser):
    """Finds the <script> elements the CSP would refuse: no `src` (a `data-src` is not one), or any code of their own."""

    def __init__(self) -> None:
        super().__init__()
        self.found = False
        self._in_script = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script":
            self._in_script = True
            self.found |= not dict(attrs).get("src")

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._in_script = False

    def handle_data(self, data: str) -> None:
        self.found |= self._in_script and bool(data.strip())


def has_inline_script(html: str) -> bool:
    parser = _InlineScripts()
    parser.feed(html)
    parser.close()
    return parser.found


def check_page(html: str) -> None:
    """The family strip is pasted unedited, <html> marks Realms current and picks the "runs in your browser" label
    suffix (dh-shared 1.2.4 data-dh-label), and there is no inline script or style."""
    if _strip_markup((DH / "dh-strip.html").read_text()) not in _strip_markup(html):
        sys.exit("arena/src/index.html: the strip differs from site/vendor/dh/dh-strip.html; paste it again, unedited")
    if not re.search(r'<html\b[^>]*\sdata-dh-site="realms"', html):
        sys.exit('arena/src/index.html: <html> needs data-dh-site="realms"')
    if not re.search(r'<html\b[^>]*\sdata-dh-label="browser"', html):
        sys.exit('arena/src/index.html: <html> needs data-dh-label="browser" (strip label: "runs in your browser")')
    if has_inline_script(html):
        sys.exit("arena/src/index.html has an inline <script>: the CSP allows none")
    if re.search(r"<style\b|\sstyle=", html, re.I):
        sys.exit("arena/src/index.html has inline styles: put them in style.css (the CSP allows none)")
    if len(re.findall(r"<h1\b", html, re.I)) != 1:
        sys.exit("arena/src/index.html needs exactly one <h1> (search engines flag more): dialogs use <h2>")


# The 404 page's own sheet (arena/src/not-found.css). dh-tokens.css is variables only: with just that, the page
# renders as browser defaults on white.
NOT_FOUND_CSS = "/not-found.css"


class _NotFoundMarks(HTMLParser):
    """Quote style, attribute order and case are all valid HTML. A literal `rel="canonical"` (or
    `name="robots" content="noindex"`) misses them, so a 404 can claim the home page as canonical or a valid
    noindex is rejected."""

    def __init__(self) -> None:
        super().__init__()
        self.canonical = False
        self.noindex = False
        self.styled = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        got = dict(attrs)
        # Root-relative, because Pages serves the page at any depth: a relative href 404s under /a/b.
        if (
            tag == "link"
            and "stylesheet" in (got.get("rel") or "").lower().split()
            and got.get("href") == NOT_FOUND_CSS
        ):
            self.styled = True
        for name, value in attrs:
            # rel is a token list (`rel="icon canonical"` is still a canonical link).
            if name == "rel" and "canonical" in (value or "").lower().split():
                self.canonical = True
        if tag != "meta":
            return
        names = [value.lower() for name, value in attrs if name == "name" and value]
        if "robots" not in names:
            return
        for name, value in attrs:
            if name == "content" and value and _robots_noindex(value):
                self.noindex = True


def _robots_noindex(content: str) -> bool:
    """True when a robots content value includes noindex, or none (which means noindex, nofollow)."""
    for part in content.lower().split(","):
        part = part.strip()
        if part in ("noindex", "none") or part.startswith("noindex "):
            return True
    return False


def check_not_found(html: str) -> None:
    """arena/src/404.html: Pages serves it with a 404 for unknown paths; without it, every path is the home page with
    a 200 (soft 404s). It must not be indexed or claim the home page as canonical, and it obeys the same CSP."""
    marks = _NotFoundMarks()
    marks.feed(html)
    marks.close()
    if not marks.noindex:
        sys.exit('arena/src/404.html needs <meta name="robots" content="noindex">')
    if marks.canonical:
        sys.exit("arena/src/404.html must not have a canonical link")
    if has_inline_script(html) or re.search(r"<style\b|\sstyle=", html, re.I):
        sys.exit("arena/src/404.html has an inline script or style: the CSP allows none")
    if not marks.styled:
        sys.exit(
            'arena/src/404.html needs <link rel="stylesheet" href="/not-found.css">: the tokens alone style nothing'
        )


# Cloudflare Web Analytics is on for the zone: Cloudflare adds its beacon tag at the edge, and the tag
# loads this one script. It reports to this site's own /cdn-cgi/rum, so connect-src is unchanged.
BEACON = "https://static.cloudflareinsights.com"


def _js_template(source: str, start: str) -> str:
    """The text of a JS template literal that begins at `start` in `source`. Only a plain one (no ${...} and no
    escapes, so its source is its value); anything else stops the build rather than hash the wrong text."""
    i = source.find(start)
    if i < 0:
        sys.exit(f"agent runtime: {start!r} not found (did a re-sync change it?)")
    i += len(start)
    j = source.index("`", i)
    text = source[i:j]
    if "${" in text or "\\" in text:
        sys.exit(f"agent runtime: {start!r} is not a plain template literal; hash it another way")
    return text


def runtime_style_hash() -> str:
    """CSP hash of the one <style> the agent runtime injects (runtime/ui.js mountApp: BASE_CSS, which starts with
    cruse-render.js's PRESENTATION_CSS). Hashing it keeps style-src free of 'unsafe-inline'; the runtime's few style=""
    attributes stay blocked and chat.css stands in for them."""
    rt = AGENTIFY / "runtime"
    presentation = _js_template((rt / "cruse-render.js").read_text(), "export const PRESENTATION_CSS = `")
    base = _js_template((rt / "ui.js").read_text(), "const BASE_CSS = PRESENTATION_CSS + `")
    digest = hashlib.sha256((presentation + base).encode()).digest()
    return f"'sha256-{base64.b64encode(digest).decode()}'"


def headers() -> str:
    """Cloudflare Pages _headers. 'wasm-unsafe-eval' lets Pyodide compile its WebAssembly (it allows no JS eval);
    the game runs in a same-origin module worker, MapLibre's tile worker from a blob: URL. The chat adds its LLM
    providers to connect-src and its runtime's one <style> by hash."""
    csp = "; ".join(
        [
            "default-src 'self'",
            f"script-src 'self' {BEACON} 'wasm-unsafe-eval' {MAPLIBRE}.js",
            f"style-src 'self' {MAPLIBRE}.css {runtime_style_hash()}",
            f"img-src 'self' data: blob: {BASEMAP}",
            f"connect-src 'self' {BASEMAP} {' '.join(LLM_PROVIDERS)}",
            "worker-src 'self' blob:",
            "child-src 'self' blob:",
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
/pyodide/*
  Cache-Control: public, max-age=31536000, immutable
/py/*
  Cache-Control: public, max-age=31536000, immutable
/tiles/*
  Cache-Control: public, max-age=86400, stale-while-revalidate=604800
/arena.json
  Cache-Control: no-cache
/regions.json
  Cache-Control: no-cache
/regions/*
  Cache-Control: no-cache
/
  Cache-Control: no-cache
"""


# -- Pyodide and wheels ----------------------------------------------------------------------------


def _wheels(lock: dict) -> list[dict]:
    """PACKAGES and everything they depend on, from Pyodide's lock file."""
    pkgs, want, seen = lock["packages"], list(PACKAGES), set()
    while want:
        name = want.pop().lower().replace("_", "-")
        if name in seen:
            continue
        seen.add(name)
        want += pkgs[name].get("depends", [])
    return [pkgs[n] for n in sorted(seen)]


class _HttpOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is a new URL. Refuse one that leaves http(s), which the default handler would follow."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme not in ("http", "https"):
            raise ValueError(f"refusing a non-http(s) URL: {newurl!r}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _http_opener() -> urllib.request.OpenerDirector:
    """Handlers for http and https only, so a redirect cannot switch to file:, ftp: or data: either."""
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(),
        urllib.request.UnknownHandler(),
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        _HttpOnlyRedirect(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


def download(url: str) -> bytes:
    """The body at an https URL. urllib also opens file:, ftp: and data:, so anything else is refused."""
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise ValueError(f"refusing a non-http(s) URL: {url!r}")
    with _http_opener().open(url, timeout=60) as resp:
        return resp.read()


def copy_pyodide(dest: Path) -> list[str]:
    if not PYODIDE.exists():
        sys.exit("arena/node_modules/pyodide is missing: run `npm ci` in arena/")
    version = json.loads((PYODIDE / "package.json").read_text())["version"]
    dest.mkdir(parents=True, exist_ok=True)  # a failed fetch leaves the directory; the next run continues
    for f in PYODIDE_CORE:
        shutil.copy2(PYODIDE / f, dest / f)
    lock = json.loads((PYODIDE / "pyodide-lock.json").read_text())
    CACHE.mkdir(parents=True, exist_ok=True)
    for pkg in _wheels(lock):
        file_name = safe_name(pkg["file_name"], label="wheel file name")
        cached = CACHE / file_name
        if not cached.exists() or hashlib.sha256(cached.read_bytes()).hexdigest() != pkg["sha256"]:
            url = f"https://cdn.jsdelivr.net/pyodide/v{version}/full/{file_name}"
            print(f"  fetching {file_name}")
            data = download(url)
            if hashlib.sha256(data).hexdigest() != pkg["sha256"]:
                sys.exit(f"{file_name}: sha256 does not match pyodide-lock.json")
            cached.write_bytes(data)
        shutil.copy2(cached, dest / file_name)
    return list(PACKAGES)


# -- the game's Python -----------------------------------------------------------------------------


def _package_dir(name: str) -> Path:
    spec = importlib.util.find_spec(name)
    if spec is None or spec.origin is None:
        sys.exit(f"{name} is not installed here: run `make install` and build with the project venv")
    return Path(spec.origin).parent


def _put(z: zipfile.ZipFile, arc: str, data: bytes) -> None:
    """One entry with a fixed timestamp and mode, so the archive (and its hashed name) depends on content only."""
    info = zipfile.ZipInfo(arc, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, 0o644 << 16
    z.writestr(info, data, compresslevel=9)


def _add_tree(z: zipfile.ZipFile, src: Path, arc: str, skip: tuple[str, ...] = ()) -> None:
    for p in sorted(src.rglob("*")):
        rel = p.relative_to(src)
        if p.is_dir() or any(part in skip for part in rel.parts) or p.suffix not in (".py", ".sql", ".json"):
            continue
        _put(z, f"{arc}/{rel.as_posix()}", p.read_bytes())


def load_index() -> list[dict]:
    return json.loads((HERE / "regions.json").read_text())["regions"]


def python_zip(dest: Path, regions: list[dict]) -> str:
    """Zip what the worker unpacks next to Pyodide; returns its file name (content-hashed). The regions go in as
    data/regions.json with the committed world manifests (never dist's, whose styles depend on the tiles), so the
    browser and the CPython reference build the same worlds."""
    tmp = dest / "realms.zip"
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        _add_tree(z, ROOT / "src" / "atlas_realms", "atlas_realms", ("__pycache__", "_version.py"))
        _add_tree(z, _package_dir("argus_atlas"), "argus_atlas", ATLAS_SKIP)
        _add_tree(z, _package_dir("structlog"), "structlog", ("__pycache__",))
        # arena_bridge joins region paths with argus_cortex.fs. The package __init__ imports backends the browser
        # doesn't carry, and fs.py is stdlib only, so the zip gets that module and a stub package.
        fs = importlib.util.find_spec("argus_cortex.fs")
        if fs is None or fs.origin is None:
            sys.exit("argus_cortex.fs is not installed here: run `make install` and build with the project venv")
        _put(z, "argus_cortex/__init__.py", b'"""Packed for the arena: fs.py only."""\n')
        _put(z, "argus_cortex/fs.py", Path(fs.origin).read_bytes())
        _put(z, "arena_bridge.py", (HERE / "py" / "arena_bridge.py").read_bytes())
        _put(z, "parity_scenario.py", (HERE / "py" / "parity_scenario.py").read_bytes())
        index = []
        for r in regions:
            # Keyed by region id like the manifest: two regions' outlines may share a file name.
            rid = safe_name(r["id"], label="region id")
            outline = f"outline/{rid}{Path(r['outline']).suffix}"
            _put(z, f"data/{outline}", (ROOT / r["outline"]).read_bytes())
            _put(z, f"data/world/{rid}.json", (ROOT / r["manifest"]).read_bytes())
            index.append({**_public(r), "manifest": f"world/{rid}.json", "outline": outline})
        _put(z, "data/regions.json", json.dumps({"regions": index}).encode())
    digest = hashlib.sha256(tmp.read_bytes()).hexdigest()[:12]
    name = f"realms-{digest}.zip"
    tmp.rename(dest / name)
    return name


# -- tiles -----------------------------------------------------------------------------------------


def _public(r: dict) -> dict:
    """What the page and the worker are told about a region (no build paths)."""
    return {k: r[k] for k in ("id", "title", "place", "spawns", "news") if k in r}


def region_tiles(r: dict, use_tiles: bool) -> Path | None:
    """The region's exported tiles, if the build uses tiles and they are here."""
    tiles = ROOT / r["tiles"]
    return tiles if use_tiles and (tiles / "manifest.json").exists() else None


def world_manifest(r: dict, tiles: Path | None) -> dict:
    from atlas_realms.tiles import chunks_bounds

    m = json.loads((ROOT / r["manifest"]).read_text())
    m.pop("_comment", None)
    m["region"] = _public(r)
    m["bounds"] = chunks_bounds(m["ready_chunks"])  # exact tile edges: older exports rounded them outward
    if tiles is None:
        m["styles"], m["placeholder"] = [], True
    else:
        have = {s["name"] for s in json.loads((tiles / "manifest.json").read_text())["styles"]}
        kept = []
        for s in m["styles"]:
            name = s.get("name")
            if name not in have:
                continue
            try:
                folder = safe_join(tiles, safe_name(name, label="style"))
            except (PathRefused, TypeError):
                continue
            if folder.is_dir():
                kept.append(s)
        m["styles"] = kept
        m["placeholder"] = not m["styles"]
    base = f"tiles/{r['id']}"
    m["tile_url"] = base + "/{style}/{z}/{x}/{y}.webp"  # plain files: Pages serves no range requests
    m["tile_format"] = f"webp q{TILE_QUALITY}"
    m["labels_url"] = f"{base}/labels.geojson" if tiles and (tiles / "labels.geojson").exists() else None
    return m


def copy_tiles(tiles: Path, dest: Path, manifest: dict, outline: Path, mask: Path | None = None) -> tuple[int, int]:
    """An XYZ folder of WebP q88 tiles per style (indistinguishable from the PNGs at device scale 2 and ~10x smaller,
    see DESIGN.md), with the block's open-sea chunks painted in (sea_fill.py), built once per set of source tiles and
    cached. Returns the source tile count and the bytes written."""
    from sea_fill import VERSION as FILL_VERSION
    from sea_fill import fill
    from sea_fog import sea_sample
    from tiles_webp import export

    from atlas_realms.seed import sea_chunks

    baked = {tuple(c) for c in manifest["ready_chunks"]}
    sea = sea_chunks(baked, outline, manifest["chunk_zoom"])
    dest.mkdir(parents=True, exist_ok=True)
    n = size = 0
    for s in manifest["styles"]:
        name = safe_name(s["name"], label="style name")
        src = sorted(safe_join(tiles, name).rglob("*.png"))
        coast = mask if name in MASKED_SEA and mask is not None and mask.exists() else None
        coast_key = hashlib.sha256(coast.read_bytes()).hexdigest() if coast else "-"
        key = hashlib.sha256(
            f"xyz:webp{TILE_QUALITY}:fill{FILL_VERSION}:{sorted(sea)}:coast{coast_key}".encode()
            + b"".join(f"{p}:{p.stat().st_size}:{p.stat().st_mtime_ns}".encode() for p in src)
        ).hexdigest()[:16]
        cached = HERE / ".cache" / "tiles" / f"{name}-{key}"
        if not (cached / "done").exists():
            root = tiles
            got = sea_sample(tiles, name, manifest)
            if got and sea:
                root = HERE / ".cache" / "filled"
                r = fill(tiles, name, manifest, sea, got[0], root, coast)
                faded = ", painted sea faded offshore" if coast else ""
                print(f"  painted {r['sea_chunks']} open-sea chunks into {name} ({r['tiles_written']} tiles{faded})")
            print(f"  encoding {name} ({len(src)} source tiles, WebP q{TILE_QUALITY})")
            if cached.exists():
                shutil.rmtree(cached)
            export(root, name, cached, TILE_QUALITY)
            (cached / "done").write_text("")
        style_dest = safe_join(dest, name)
        if style_dest.exists():  # a previous build's tiles: replace them, never merge stale ones in
            shutil.rmtree(style_dest)
        shutil.copytree(cached, style_dest, ignore=shutil.ignore_patterns("done"))
        n += len(src)
        size += sum(p.stat().st_size for p in cached.rglob("*.webp"))
    if manifest["labels_url"]:
        shutil.copy2(tiles / "labels.geojson", dest / "labels.geojson")
    return n, size


def add_fog(out: Path, manifest: dict) -> None:
    """The mist outside the region's baked block, and the pan limits it covers (sea_fog.py)."""
    from sea_fog import fog_image

    rid = safe_name(manifest["region"]["id"], label="region id")
    name = f"fog-{rid}.webp"
    image, limits, corners = fog_image(manifest["bounds"])
    safe_join(out, name).write_bytes(image)
    manifest["fog"] = {"image": name, "coordinates": corners, "limits": limits}


def add_sea(tiles: Path, dest: Path, manifest: dict, prefix: str) -> None:
    """Each style's own sea (colour and texture) for the block's unbaked, all-sea chunks (sea_fog.py)."""
    from sea_fog import sea_sample

    for s in manifest["styles"]:
        name = safe_name(s["name"], label="style name")
        got = sea_sample(tiles, name, manifest)
        if got is None:
            continue
        s["sea"], texture = got
        safe_join(dest, f"sea-{name}.png").write_bytes(texture)
        s["sea_texture"] = f"{prefix}/sea-{name}.png"
        print(f"  sea for {name}: {s['sea']} ({len(texture) / 1024:.0f} KiB texture)")


# -- main ------------------------------------------------------------------------------------------


def build(out: Path, use_tiles: bool) -> None:
    html = (SRC / "index.html").read_text()
    check_page(html)
    check_not_found((SRC / "404.html").read_text())
    if not (SRC / NOT_FOUND_CSS.lstrip("/")).is_file():
        sys.exit(f"arena/src{NOT_FOUND_CSS} is missing: 404.html links it")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for p in SRC.iterdir():
        (shutil.copytree if p.is_dir() else shutil.copy2)(p, out / p.name)
    add_chat(out / "chat")
    version_assets(out)
    (out / "vendor" / "dh").mkdir(parents=True)
    for f in DH_FILES:
        shutil.copy2(DH / f, out / "vendor" / "dh" / f)
    for f in ("favicon.ico", "icon.svg", "apple-icon.png"):  # the argus-atlas favicon set, as site/ uses it
        shutil.copy2(ROOT / "site" / f, out / f)
    regions = load_index()
    packages = copy_pyodide(out / "pyodide")
    py = python_zip(out / "py", regions)
    # Everything the worker downloads before Python starts, with sizes, so the loading bar shows real progress.
    preload = [f"pyodide/{f}" for f in PYODIDE_CORE] + sorted(
        f"pyodide/{w.name}" for w in (out / "pyodide").glob("*.whl")
    )
    preload.append(f"py/{py}")
    (out / "arena.json").write_text(
        json.dumps(
            {
                "python": f"py/{py}",
                "packages": packages,
                "preload": [{"url": u, "bytes": (out / u).stat().st_size} for u in preload],
            }
        )
    )
    (out / "_headers").write_text(headers())
    index = []
    (out / "regions").mkdir()
    for r in regions:
        rid = safe_name(r["id"], label="region id")  # it names files and folders below
        tiles = region_tiles(r, use_tiles)
        manifest = world_manifest(r, tiles)
        add_fog(out, manifest)
        if tiles is not None and not manifest["placeholder"]:
            prefix = f"tiles/{rid}"
            mask = ROOT / "data" / "masks" / f"{rid}.png"
            n, size = copy_tiles(tiles, out / prefix, manifest, ROOT / r["outline"], mask)
            add_sea(tiles, out / prefix, manifest, prefix)
            names = ", ".join(s["name"] for s in manifest["styles"])
            print(f"  {rid}: {n} source tiles -> {size / 2**20:.1f} MiB of WebP tiles ({names})")
        else:
            print(f"  {rid}: no tiles (placeholder basemap)")
        # After the tiles: they add each style's sea.
        (out / "regions" / f"{rid}.json").write_text(json.dumps(manifest, indent=1))
        index.append(
            {
                **_public(r),
                "manifest": f"regions/{rid}.json",
                "bounds": manifest["bounds"],
                "styles": [s["name"] for s in manifest["styles"]],
                "placeholder": manifest["placeholder"],
            }
        )
    (out / "regions.json").write_text(json.dumps({"default": regions[0]["id"], "regions": index}, indent=1))
    files = [p for p in out.rglob("*") if p.is_file()]
    biggest = max(files, key=lambda p: p.stat().st_size)
    total = sum(p.stat().st_size for p in files)
    print(f"arena/dist: {len(files)} files, {total / 2**20:.1f} MiB; largest {biggest.relative_to(out)} "
          f"{biggest.stat().st_size / 2**20:.1f} MiB")  # fmt: skip
    check_pages_limits(out, files)


def add_chat(chat: Path) -> None:
    """The chat's runtime (the pinned vendored copy) beside its actions, and its network built and checked by the
    runtime's own build: realms.network.json, plus the discovery files and the action bridge it writes (the bridge
    shares no actions; frame-ancestors 'none' keeps other sites from framing it)."""
    import subprocess

    sys.path.insert(0, str(HERE / "scripts"))
    from vendor_agentify import problems

    bad = problems()
    if bad:
        sys.exit("arena/vendor/agentify-website differs from its pin: " + "; ".join(bad))
    shutil.copytree(AGENTIFY / "runtime", chat / "runtime")
    node = shutil.which("node")
    if node is None:
        sys.exit("the chat's network is built with node (arena/vendor/agentify-website/scripts/build_network.mjs)")
    build = AGENTIFY / "scripts" / "build_network.mjs"
    try:
        r = subprocess.run(
            [node, str(build), str(chat / "realms.hocon"), "--manifest", str(chat / "agent-manifest.json")],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        sys.exit("the chat's network check timed out")
    if r.returncode != 0 or "WARNING" in r.stdout + r.stderr:
        sys.exit(f"the chat's network failed its check:\n{r.stdout}{r.stderr}")


def _version(out: Path, page: str, ref: str, asset: str) -> None:
    """Point `ref` in `page` at `asset?v=<content hash>`."""
    tag = hashlib.sha256((out / asset).read_bytes()).hexdigest()[:12]
    text = (out / page).read_text()
    if text.count(ref) != 1:
        sys.exit(f"arena/src/{page}: expected {ref} once, to version {asset}")
    (out / page).write_text(text.replace(ref, ref.replace(asset, f"{asset}?v={tag}")))


def version_assets(out: Path) -> None:
    """Content-hashed URLs for the page's code: Cloudflare gives .js and .css a 4-hour browser max-age, so a fixed
    URL let a browser pair a new index.html with the last deploy's app.js. The worker first, so app.js's hash
    covers it."""
    _version(out, "app.js", 'new Worker("worker.mjs"', "worker.mjs")
    _version(out, "app.js", 'import("./chat/mount.js")', "chat/mount.js")
    _version(out, "index.html", 'src="app.js"', "app.js")
    _version(out, "index.html", 'href="style.css"', "style.css")


def check_pages_limits(out: Path, files: list[Path]) -> None:
    """Cloudflare Pages: at most 25 MiB per file and 20,000 files per deployment. And plain files only: Pages doesn't
    answer range requests, so nothing may need them (no .pmtiles)."""
    from tiles_webp import PAGES_FILES, PAGES_MAX

    big = [p for p in files if p.stat().st_size > PAGES_MAX]
    if big:
        sys.exit(f"over the Pages 25 MiB per-file limit: {', '.join(str(p.relative_to(out)) for p in big)}")
    if len(files) > PAGES_FILES:
        sys.exit(f"{len(files)} files: over the Pages limit of {PAGES_FILES:,} per deployment")
    ranged = [p for p in files if p.suffix == ".pmtiles"]
    if ranged:
        sys.exit(
            f"range-request archives can't be served from Pages: {', '.join(str(p.relative_to(out)) for p in ranged)}"
        )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--tiles", action="store_true", help="paint each region from its `tiles` export where present")
    p.add_argument("--out", type=Path, default=HERE / "dist")
    p.add_argument("--check", action="store_true", help="only check the page and render the headers")
    a = p.parse_args()
    if a.check:
        check_page((SRC / "index.html").read_text())
        check_not_found((SRC / "404.html").read_text())
        assert "wasm-unsafe-eval" in headers()
        print("arena/: strip, marker, one h1, a noindex 404 page, no inline scripts or styles, CSP ok")
        return
    build(a.out, a.tiles)


if __name__ == "__main__":
    main()
