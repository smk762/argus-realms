"""The solo arena in one process: what `atlas_realms.api` serves over HTTP, as `Arena.call()`.

The browser build runs this in Pyodide inside a Web Worker (`arena/src/worker.mjs`); the parity tests run it under
CPython too. There is no server: the client's requests become calls here, with the wall clock passed in (`now`, in
seconds) so the lazy catch-up ticking works exactly as on the server. One session per tab, id "local".

Seeding: the session's battle secret is its game seed (32 bytes, random unless the client passes `seed`). Bots and
the news desk already derive their randomness from it, so a seed plus the same orders at the same ticks replays the
game. The shared world's drand beacon is not used here.

Regions: the arena offers several maps (`regions.json`: an id, a title, the world manifest, the land outline and the
spawn points of each). A new game picks one; the session remembers it, and a restored save says which it is.

Saving: `save()` returns the session as a versioned JSON envelope plus compressed JSON state for the client's
localStorage, `restore()` checks the raw envelope (format version, rules-build hash, region) first and then validates
the JSON session as data only. A blob from another build or map is refused (409) and any malformed blob is refused
(422) so the client starts a fresh game.
"""

import base64
import contextlib
import hashlib
import json
import os
import sys
import threading
import types
import zlib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


def _stub_db_driver() -> None:
    """psycopg has no Pyodide build. `atlas_realms.seed` and `atlas_realms.db` import it at module level for the shared
    world's database path, which the solo arena never takes; a stub keeps those imports working and fails loudly if
    anything does try to connect."""
    try:
        import psycopg  # noqa: F401
    except ImportError:

        def no_db(*_a, **_k):
            raise RuntimeError("no database in the browser build")

        pg = types.ModuleType("psycopg")
        pg.Connection = object
        pg.connect = no_db
        pg_types = types.ModuleType("psycopg.types")
        pg_json = types.ModuleType("psycopg.types.json")
        pg_json.Jsonb = no_db
        pg.types, pg_types.json = pg_types, pg_json
        sys.modules.update({"psycopg": pg, "psycopg.types": pg_types, "psycopg.types.json": pg_json})


_stub_db_driver()

from argus_cortex.fs import safe_join  # noqa: E402
from pydantic import BaseModel, ConfigDict, ValidationError  # noqa: E402

from atlas_realms.bots import Bot  # noqa: E402
from atlas_realms.news import STRAIT  # noqa: E402
from atlas_realms.protocol import Control, Looks, NewSolo, OrderIn, check_new, meta  # noqa: E402
from atlas_realms.rules.combat import BattleResult  # noqa: E402
from atlas_realms.rules.tunables import Tunables  # noqa: E402
from atlas_realms.solo import Session, build_world  # noqa: E402
from atlas_realms.tick.engine import BattleRecord  # noqa: E402
from atlas_realms.tick.world import Contract, Order, World  # noqa: E402, F401

SID = "local"
# 2: the open strait (all-sea chunks in the block are playable); 3: regions (the session records its map);
# 4: raw JSON envelope + compressed JSON session (no pickle). Older saves are refused.
SAVE_VERSION = 4
MAX_ENVELOPE_BYTES = 1024
MAX_SAVE_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class Region:
    id: str
    title: str
    manifest: dict
    outline: Path
    spawns: tuple[tuple[float, float], ...]
    desk: dict | None = None  # the news desk's paper and place names (news.STRAIT's keys); None = Cook Strait's

    def summary(self) -> dict:
        return {"id": self.id, "title": self.title}


def _under(root: Path, rel: str) -> Path:
    """`rel`, a path read from the index, under `root`; one that leaves it is refused.

    `\\` is a separator on Windows and a literal character on POSIX. Normalise it to `/` before the containment
    check so a Windows-style traversal cannot hide as a single filename under `root`.
    """
    try:
        return safe_join(root, rel.replace("\\", "/"), label="regions")
    except ValueError as exc:
        raise ValueError(f"regions: {rel!r} is outside {root}") from exc


def load_regions(index: Path, root: Path) -> list[Region]:
    """The regions listed in `index` (arena/regions.json, or the build's copy in the zip): [{id, title, manifest,
    outline, spawns}], the paths relative to `root`. The first is the default."""
    out = []
    for r in json.loads(index.read_text())["regions"]:
        manifest = json.loads(_under(root, r["manifest"]).read_text())
        spawns = tuple((float(lat), float(lng)) for lat, lng in r["spawns"])
        out.append(Region(r["id"], r["title"], manifest, _under(root, r["outline"]), spawns, r.get("news")))
    return out


class _SavedBattle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hex: str
    attacker_unit: int
    defender_unit: int | None
    seed_hex: str
    result: BattleResult
    defender_user: int | None = None
    shield_absorbed: int = 0

    @classmethod
    def from_record(cls, b: BattleRecord) -> "_SavedBattle":
        return cls(
            hex=b.hex,
            attacker_unit=b.attacker_unit,
            defender_unit=b.defender_unit,
            seed_hex=b.seed.hex(),
            result=b.result,
            defender_user=b.defender_user,
            shield_absorbed=b.shield_absorbed,
        )

    def to_record(self) -> BattleRecord:
        return BattleRecord(
            hex=self.hex,
            attacker_unit=self.attacker_unit,
            defender_unit=self.defender_unit,
            seed=bytes.fromhex(self.seed_hex),
            result=self.result,
            defender_user=self.defender_user,
            shield_absorbed=self.shield_absorbed,
        )


class _SavedSession(BaseModel):
    model_config = ConfigDict(extra="forbid")

    world: World
    bots: list[Bot]
    names: dict[int, str]
    secret_hex: str
    tick_every: float
    paused: bool
    t: Tunables
    region: str
    desk: dict[str, str]
    battles: list[tuple[int, _SavedBattle]]
    results: list[tuple[int, str]]
    history: list[tuple[int, _SavedBattle]]
    looks: dict[int, str]
    events: list[dict]
    pending: list[Order]
    next_order: int
    last: float

    @classmethod
    def from_session(cls, s: Session) -> "_SavedSession":
        return cls(
            world=s.world,
            bots=s.bots,
            names=s.names,
            secret_hex=s.secret.hex(),
            tick_every=s.tick_every,
            paused=s.paused,
            t=s.t,
            region=s.region,
            desk=s.desk,
            battles=[(tick, _SavedBattle.from_record(b)) for tick, b in s.battles],
            results=list(s.results.items()),
            history=[(tick, _SavedBattle.from_record(b)) for tick, b in s.history],
            looks=s.looks,
            events=s.events,
            pending=s._pending,
            next_order=s._next_order,
            last=s._last,
        )

    def to_session(self) -> Session:
        return Session(
            world=self.world,
            bots=self.bots,
            names=self.names,
            secret=bytes.fromhex(self.secret_hex),
            tick_every=self.tick_every,
            paused=self.paused,
            t=self.t,
            region=self.region,
            desk=self.desk,
            battles=[(tick, b.to_record()) for tick, b in self.battles],
            results=dict(self.results),
            history=[(tick, b.to_record()) for tick, b in self.history],
            looks=self.looks,
            events=self.events,
            _pending=self.pending,
            _next_order=self.next_order,
            _last=self.last,
            lock=threading.Lock(),
        )


def _decompress_save(data: bytes, limit: int = MAX_SAVE_BYTES) -> bytes:
    d = zlib.decompressobj()
    out = d.decompress(data, limit + 1)
    if len(out) > limit or d.unconsumed_tail:
        raise ValueError("save exceeds size limit")
    out += d.flush()
    if len(out) > limit or not d.eof:
        raise ValueError("corrupt or oversized save")
    return out


class HttpError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def rules_build() -> str:
    """A short hash of the game's Python sources: saves are only loaded by the build that wrote them."""
    import atlas_realms

    root = Path(atlas_realms.__file__).parent
    h = hashlib.sha256()
    for p in sorted(root.rglob("*.py")):
        if p.name == "_version.py":  # written from git at install time, not part of the rules
            continue
        h.update(p.relative_to(root).as_posix().encode() + b"\0" + p.read_bytes())
    return h.hexdigest()[:16]


class Arena:
    def __init__(self, regions: list[Region]):
        if not regions:
            raise ValueError("no regions")
        self.regions = {r.id: r for r in regions}
        self.default = regions[0].id
        self.session: Session | None = None
        self.build = rules_build()

    # -- the API --------------------------------------------------------------------------------

    def call(self, method: str, url: str, body: dict | None = None, now: float = 0.0) -> dict:
        """One request, routed like atlas_realms.api. Raises HttpError for what the server answers 4xx."""
        parts = urlsplit(url)
        path = [p for p in parts.path.split("/") if p]
        query = {k: v[-1] for k, v in parse_qs(parts.query).items()}
        try:
            return self._route(method.upper(), path, query, body or {}, now)
        except ValidationError as e:
            raise HttpError(422, e.errors(include_url=False)[0]["msg"]) from e

    def _route(self, method: str, path: list[str], query: dict, body: dict, now: float) -> dict:
        if path == ["api", "regions"]:
            return {"default": self.default, "regions": [r.summary() for r in self.regions.values()]}
        if path == ["api", "manifest"]:
            return self._region(query.get("region") or (self.session.region if self.session else None)).manifest
        if path == ["api", "meta"]:
            return meta()
        if path == ["api", "solo"] and method == "POST":
            return self.new(body, now)
        if len(path) != 4 or path[:2] != ["api", "solo"]:
            raise HttpError(404, "not found")
        s = self._get(path[2])
        verb = path[3]
        if verb == "hexes":
            return s.hex_geojson()
        if verb == "fog":
            return s.fog()
        if verb == "state":
            s.catch_up(now)
            return s.state()
        if verb == "orders" and method == "POST":
            o = OrderIn.model_validate(body)
            s.catch_up(now)  # the order joins the next tick due from now, not one already past (restore's shield aside)
            try:
                return {"id": s.submit(o.kind, o.payload)}
            except ValueError as e:
                raise HttpError(422, str(e)) from e
        if verb == "control" and method == "POST":
            c = Control.model_validate(body)
            s.catch_up(now)
            if c.paused is not None:
                s.paused = c.paused
            if c.tick_every is not None:
                s.tick_every = c.tick_every
            return {"paused": s.paused, "tick_every": s.tick_every}
        if verb == "odds":
            s.catch_up(now)
            return s.odds()
        if verb == "report":
            s.catch_up(now)
            try:
                since = int(query.get("since", 0))
            except ValueError as e:
                raise HttpError(422, "since must be a tick number") from e
            return s.report(since)
        if verb == "looks" and method == "POST":
            lk = Looks.model_validate(body)
            try:
                s.set_look(lk.shield)
            except PermissionError as e:
                raise HttpError(403, str(e)) from e
            except ValueError as e:
                raise HttpError(422, str(e)) from e
            return {"shield": lk.shield}
        raise HttpError(404, "not found")

    def _region(self, rid: str | None) -> Region:
        r = self.regions.get(rid or self.default)
        if r is None:
            raise HttpError(422, f"unknown region {rid!r}")
        return r

    def _get(self, sid: str) -> Session:
        if sid != SID or self.session is None:
            raise HttpError(404, "no such session")
        return self.session

    def new(self, body: dict, now: float) -> dict:
        body = dict(body)
        seed = body.pop("seed", None)
        req = NewSolo.model_validate(body)
        if seed is not None and not isinstance(seed, str):
            raise HttpError(422, "seed must be a hex string")
        try:
            check_new(req)
            secret = bytes.fromhex(seed) if seed else os.urandom(32)
        except ValueError as e:
            raise HttpError(422, str(e)) from e
        region = self._region(req.region)
        world = build_world(region.manifest, region.outline, list(region.spawns))
        s = Session.new(
            world,
            req.name,
            req.unit_class,
            tuple(req.bots),
            req.subscriber,
            tick_every=req.tick_every,
            secret=secret,
            region=region.id,
            desk={**STRAIT, **(region.desk or {})},  # a desk missing a key keeps Cook Strait's
        )
        s._last = now
        self.session = s
        return {"id": SID, "seed": secret.hex(), "region": region.id}

    # -- saving ---------------------------------------------------------------------------------

    def save(self) -> str:
        """The session as text for localStorage: base64(envelope_json + '\\n' + zlib(session_json))."""
        s = self._get(SID)
        env = json.dumps({"v": SAVE_VERSION, "build": self.build, "region": s.region}, separators=(",", ":")).encode()
        body = _SavedSession.from_session(s).model_dump_json().encode()
        return base64.b64encode(env + b"\n" + zlib.compress(body, 6)).decode()

    def restore(self, blob: str, now: float, away: str | None = None) -> dict:
        """Load a save. Validates the raw JSON envelope (version, rules-build hash, region) before decompressing or
        parsing the JSON session payload. `away` is what the client's "When away" setting did as the tab closed:
        "pause" keeps the time it was closed out of the game, "shield" raises the shield before catch-up."""
        if not isinstance(blob, str):
            raise HttpError(422, "unreadable save")
        try:
            raw = base64.b64decode(blob.encode("ascii"), validate=True)
            nl = raw.find(b"\n", 0, MAX_ENVELOPE_BYTES + 1)
            if nl < 0:
                raise ValueError("missing save envelope")
            env = json.loads(raw[:nl])
        except Exception as e:
            raise HttpError(422, "unreadable save") from e
        if not isinstance(env, dict):
            raise HttpError(422, "unreadable save")
        if env.get("v") != SAVE_VERSION or env.get("build") != self.build:
            raise HttpError(409, "saved by another version of the game")
        region = env.get("region")
        if not isinstance(region, str) or region not in self.regions:
            raise HttpError(409, "saved on a map this build doesn't have")
        try:
            body = _decompress_save(raw[nl + 1 :])
            saved = _SavedSession.model_validate_json(body)
            if saved.region != region:
                raise ValueError("save region mismatch")
            s = saved.to_session()
        except Exception as e:
            raise HttpError(422, "unreadable save") from e
        if away == "pause":
            s.paused = True
            s._last = now
        elif away == "shield":
            with contextlib.suppress(ValueError):  # the shield order was refused: load the game anyway, unshielded
                s.submit("shield", {"on": True})
        self.session = s
        return {"id": SID, "seed": s.secret.hex(), "tick": s.world.tick, "region": s.region}

    # -- the worker's entry point ---------------------------------------------------------------

    def handle(self, request: str) -> str:
        """JSON in, JSON out, for the worker: {op, method, url, body, now, blob, away} -> {status, body}."""
        try:
            try:
                r = json.loads(request)
            except ValueError as e:
                raise HttpError(400, "request is not JSON") from e
            if not isinstance(r, dict):
                raise HttpError(400, "request must be a JSON object")
            op = r.get("op", "call")
            if op == "call":
                out = self.call(r["method"], r["url"], r.get("body"), r["now"])
            elif op == "save":
                out = {"blob": self.save(), "tick": self._get(SID).world.tick}
            elif op == "restore":
                out = self.restore(r["blob"], r["now"], r.get("away"))
            else:
                raise HttpError(400, f"unknown op {op}")
            return json.dumps({"status": 200, "body": out})
        except HttpError as e:
            return json.dumps({"status": e.status, "body": {"detail": e.detail}})
        except Exception as e:  # never throw into the worker: every request gets a {status, body} answer
            return json.dumps({"status": 500, "body": {"detail": f"{type(e).__name__}: {e}"}})
