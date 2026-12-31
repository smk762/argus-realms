"""The browser arena's in-process API (arena/py/arena_bridge.py) under CPython. The Pyodide side is checked against
this by arena/test/parity.test.mjs."""

import ast
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "arena" / "py"))

from arena_bridge import Arena, HttpError, load_regions  # noqa: E402

REGIONS = load_regions(ROOT / "arena" / "regions.json", ROOT)
SEED = "ab" * 32


@pytest.fixture
def arena():
    a = Arena(REGIONS)
    r = a.call("POST", "/api/solo", {"name": "t", "unit_class": "tank", "tick_every": 0.25, "seed": SEED}, now=100.0)
    assert r == {"id": "local", "seed": SEED, "region": "cook-strait"}
    return a


def test_routes_like_the_server(arena):
    assert "marine" in arena.call("GET", "/api/meta")["classes"]
    assert arena.call("GET", "/api/manifest")["ready_chunks"]
    assert len(arena.call("GET", "/api/solo/local/hexes")["features"]) > 50
    st = arena.call("GET", "/api/solo/local/state", now=100.0)
    assert st["tick"] == 0 and len(st["players"]) == 9
    st = arena.call("GET", "/api/solo/local/state", now=101.0)  # 1 s at 0.25 / PACE per tick = 6 ticks
    assert st["tick"] == 6
    assert arena.call("POST", "/api/solo/local/control", {"paused": True}, now=101.0)["paused"] is True
    assert arena.call("GET", "/api/solo/local/state", now=500.0)["tick"] == 6
    assert arena.call("GET", "/api/solo/local/report?since=0", now=500.0)["headline"]


@pytest.mark.parametrize(
    ("method", "url", "body", "status"),
    [
        ("GET", "/api/solo/other/state", None, 404),
        ("GET", "/api/nope", None, 404),
        ("POST", "/api/solo/local/orders", {"kind": "class", "payload": {"class": "wizard"}}, 422),
        ("POST", "/api/solo/local/looks", {"shield": "gold"}, 403),
        ("POST", "/api/solo/local/control", {"tick_every": 0.01}, 422),
        ("POST", "/api/solo", {"unit_class": "wizard"}, 422),
        ("POST", "/api/solo", {"region": "atlantis"}, 422),
        ("GET", "/api/manifest?region=atlantis", None, 422),
    ],
)
def test_errors(arena, method, url, body, status):
    with pytest.raises(HttpError) as e:
        arena.call(method, url, body, now=100.0)
    assert e.value.status == status


def test_same_seed_same_game():
    def play() -> dict:
        a = Arena(REGIONS)
        a.call("POST", "/api/solo", {"tick_every": 0.25, "seed": SEED}, now=0.0)
        return a.call("GET", "/api/solo/local/state", now=20.0)  # 120 ticks

    assert play() == play()


def test_save_restore(arena):
    saved_at = arena.call("GET", "/api/solo/local/state", now=110.0)["tick"]
    blob = arena.save()
    b = Arena(REGIONS)
    assert b.restore(blob, now=110.0)["seed"] == SEED
    assert b.call("GET", "/api/solo/local/state", now=120.0) == arena.call("GET", "/api/solo/local/state", now=120.0)
    # "When away: pause" keeps the closed time out of the game.
    c = Arena(REGIONS)
    c.restore(blob, now=900.0, away="pause")
    assert c.call("GET", "/api/solo/local/state", now=900.0)["tick"] == saved_at


def test_save_from_another_build_is_refused(arena):
    blob = arena.save()
    b = Arena(REGIONS)
    b.build = "something-else"
    with pytest.raises(HttpError) as e:
        b.restore(blob, now=0.0)
    assert e.value.status == 409
    with pytest.raises(HttpError):
        b.restore("not a save", now=0.0)


def test_handle_is_json(arena):
    r = json.loads(arena.handle(json.dumps({"op": "call", "method": "GET", "url": "/api/solo/x/state", "now": 0})))
    assert r == {"status": 404, "body": {"detail": "no such session"}}
    assert json.loads(arena.handle(json.dumps({"op": "save"})))["status"] == 200


def test_regions_are_listed_and_a_game_keeps_its_region():
    a = Arena(REGIONS)
    listed = a.call("GET", "/api/regions")
    assert listed["default"] == "cook-strait"
    assert [r["id"] for r in listed["regions"]] == [r.id for r in REGIONS]
    assert a.call("GET", "/api/manifest?region=iceland")["chunk_zoom"] == 8
    r = a.call("POST", "/api/solo", {"tick_every": 0.25, "seed": SEED, "region": "iceland"}, now=0.0)
    assert r["region"] == "iceland"
    assert a.call("GET", "/api/manifest")["chunk_zoom"] == 8  # the session's own map
    zones = [f["properties"]["zone"] for f in a.call("GET", "/api/solo/local/hexes")["features"]]
    assert zones.count("spawn") == 2 and zones.count("land") > 400
    a.call("GET", "/api/solo/local/state", now=5.0)
    assert a.call("GET", "/api/solo/local/report?since=0", now=5.0)["paper"] == "The Saga Courier"
    b = Arena(REGIONS)
    assert b.restore(a.save(), now=5.0)["region"] == "iceland"


def test_a_save_from_a_missing_region_is_refused():
    a = Arena(REGIONS)
    a.call("POST", "/api/solo", {"seed": SEED, "region": "iceland"}, now=0.0)
    with pytest.raises(HttpError) as e:
        Arena([r for r in REGIONS if r.id != "iceland"]).restore(a.save(), now=0.0)
    assert e.value.status == 409


@pytest.mark.parametrize("url", ["/api/solo/local/report?since=abc", "/api/solo/local/report?since=1.5"])
def test_a_malformed_since_is_a_422(arena, url):
    with pytest.raises(HttpError) as e:
        arena.call("GET", url, now=100.0)
    assert e.value.status == 422


@pytest.mark.parametrize("seed", [12, True, ["ab"]])
def test_a_non_string_seed_is_a_422(seed):
    with pytest.raises(HttpError) as e:
        Arena(REGIONS).call("POST", "/api/solo", {"seed": seed}, now=0.0)
    assert e.value.status == 422


def test_handle_answers_even_when_the_rules_raise(arena, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("bug")

    monkeypatch.setattr(arena, "call", boom)
    r = json.loads(arena.handle(json.dumps({"op": "call", "method": "GET", "url": "/api/meta", "now": 0})))
    assert r["status"] == 500 and "bug" in r["body"]["detail"]


def test_a_save_cannot_run_code(arena, tmp_path):
    import base64
    import pickle
    import zlib

    marker = tmp_path / "pwned"

    class Evil:
        def __reduce__(self):
            return (open, (str(marker), "w"))

    blob = base64.b64encode(zlib.compress(pickle.dumps({"v": 3, "build": arena.build, "session": Evil()}))).decode()
    with pytest.raises(HttpError) as e:
        Arena(REGIONS).restore(blob, now=0.0)
    assert e.value.status == 422 and not marker.exists()


def test_design_treats_a_localstorage_save_as_untrusted():
    """The save blob is writable by any script on the origin: DESIGN and bridge must validate a raw JSON envelope first
    and never unpickle untrusted bytes."""
    text = (ROOT / "arena" / "DESIGN.md").read_text()
    assert "Pickle only ever reads the player's own save from their own origin" not in text
    assert "not a trust boundary" not in text
    assert "_SaveUnpickler" not in text
    bridge = (ROOT / "arena" / "py" / "arena_bridge.py").read_text()
    assert _unsafe_load_sites(bridge) == []
    assert "_SaveUnpickler" not in bridge


# Modules whose loaders run code or build objects from bytes. A substring test misses `from pickle import loads`,
# `import _pickle` or `__import__("pickle")`; the import machinery is what has to be checked.
UNSAFE_LOADERS = {"pickle", "_pickle", "cPickle", "shelve", "marshal", "dill"}
UNSAFE_ATTRS = {"Unpickler", "Pickler"}


def _unsafe_load_sites(source: str) -> list[str]:
    """Each place `source` imports an unsafe loader module, names one of its loaders, or imports one dynamically."""
    hits = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            hits += [f"import {a.name}" for a in node.names if a.name.split(".")[0] in UNSAFE_LOADERS]
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.module.split(".")[0] in UNSAFE_LOADERS:
                hits.append(f"from {node.module} import ...")
            loader_aliases = [a.name for a in node.names if a.name.split(".")[0] in UNSAFE_LOADERS]
            for alias in loader_aliases:
                hits.append(f"from {'.' * node.level}{node.module or ''} import {alias}")
            if node.level > 0 and not loader_aliases:
                hits.append(f"from {'.' * node.level}{node.module or ''} import ...")
        elif isinstance(node, ast.Attribute):
            if node.attr in UNSAFE_ATTRS or (isinstance(node.value, ast.Name) and node.value.id in UNSAFE_LOADERS):
                hits.append(f"{getattr(node.value, 'id', '?')}.{node.attr}")
        elif isinstance(node, ast.Call):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name in {"__import__", "import_module"}:
                arg = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "name"), None)
                if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
                    hits.append(f"{name}(<dynamic>)")
                elif arg.value.split(".")[0] in UNSAFE_LOADERS:
                    hits.append(f"{name}({arg.value!r})")
    return hits


@pytest.mark.parametrize(
    "source",
    [
        "import pickle\n",
        "import pickle as p\n",
        "import _pickle\n",
        "import cPickle as cp\n",
        "from pickle import loads\nloads(b)\n",
        "from marshal import loads\n",
        "from . import pickle\n",
        "from .. import marshal\n",
        "from . import helper\n",
        "import shelve\n",
        "import dill.loads\n",
        "x = pickle.loads(b)\n",
        "u = pickle.Unpickler(f)\n",
        "m = __import__('pickle')\n",
        "m = __import__(var)\n",
        "m = importlib.import_module('_pickle')\n",
        "m = importlib.import_module(name)\n",
        "m = importlib.import_module(name='pickle')\n",
        "m = importlib.import_module(name=mod)\n",
    ],
)
def test_pickle_guard_flags_every_import_form(source):
    assert _unsafe_load_sites(source), source


def test_pickle_guard_passes_json_only_code():
    assert (
        _unsafe_load_sites("import json\nimport importlib\nx = json.loads(b)\nm = importlib.import_module('json')\n")
        == []
    )


def test_restore_validates_raw_envelope_before_payload_and_blocks_atlas_realms_gadgets(arena, monkeypatch):
    import base64
    import zlib

    from atlas_realms.rules.dice import Dice

    called = []
    orig_init = Dice.__init__

    def tracked_init(self, seed: bytes) -> None:
        called.append(seed)
        orig_init(self, seed)

    monkeypatch.setattr(Dice, "__init__", tracked_init)

    class _Gadget:
        def __reduce__(self):
            return (Dice, (b"attacker-controlled",))

    import pickle

    # Craft an untrusted localStorage["arena-save"] pickle naming an allowed atlas_realms class, even with a bogus
    # format version and build hash. Entering via the worker's handle({"op": "restore", ...}) route must reject it
    # before any constructor runs.
    gadget_blob = base64.b64encode(
        zlib.compress(pickle.dumps({"v": 999, "build": "wrong-build", "session": _Gadget()}))
    ).decode()
    target = Arena(REGIONS)
    resp = json.loads(target.handle(json.dumps({"op": "restore", "blob": gadget_blob, "now": 0.0})))
    assert resp["status"] == 422
    assert called == []

    # Envelope checks (version, build hash, region) must run on the raw envelope before touching payload bytes.
    for env in (
        {"v": 999, "build": target.build, "region": "cook-strait"},
        {"v": 4, "build": "other-build", "region": "cook-strait"},
        {"v": 4, "build": target.build, "region": "atlantis"},
    ):
        raw_env = json.dumps(env).encode() + b"\nnot-valid-zlib"
        bad_env_blob = base64.b64encode(raw_env).decode()
        r = json.loads(target.handle(json.dumps({"op": "restore", "blob": bad_env_blob, "now": 0.0})))
        assert r["status"] == 409


def test_save_restore_roundtrips_battles_history_and_orders():
    a = Arena(REGIONS)
    a.call(
        "POST",
        "/api/solo",
        {"name": "Patron", "unit_class": "tank", "tick_every": 0.25, "subscriber": True, "seed": SEED},
        now=0.0,
    )
    a.call("POST", "/api/solo/local/looks", {"shield": "gold"}, now=0.0)
    st0 = a.call("GET", "/api/solo/local/state", now=0.0)
    bots = [u for u in st0["units"] if u["user_id"] != st0["you"]]
    a.call("POST", "/api/solo/local/orders", {"kind": "move", "payload": {"to": bots[0]["hex"]}}, now=0.0)
    a.call("GET", "/api/solo/local/state", now=20.0)  # 120 ticks: battles, captures, events, order results
    a.call("POST", "/api/solo/local/orders", {"kind": "shield", "payload": {"on": True}}, now=20.0)  # pending order
    assert a.session.battles and a.session.events and a.session.results and a.session._pending

    resp = json.loads(a.handle(json.dumps({"op": "save"})))
    assert resp["status"] == 200
    b = Arena(REGIONS)
    restored = json.loads(b.handle(json.dumps({"op": "restore", "blob": resp["body"]["blob"], "now": 20.0})))
    assert restored["status"] == 200
    assert b.call("GET", "/api/solo/local/state", now=30.0) == a.call("GET", "/api/solo/local/state", now=30.0)
    assert b.call("GET", "/api/solo/local/report?since=0", now=30.0) == a.call(
        "GET", "/api/solo/local/report?since=0", now=30.0
    )


def test_a_shield_restore_that_is_refused_still_loads_the_game(arena):
    from atlas_realms.solo import MAX_PENDING

    arena.call("POST", "/api/solo/local/control", {"paused": True}, now=100.0)
    for _ in range(MAX_PENDING):
        arena.call("POST", "/api/solo/local/orders", {"kind": "cancel"}, now=100.0)
    b = Arena(REGIONS)
    assert b.restore(arena.save(), now=200.0, away="shield")["id"] == "local"
    assert b.session is not None


def test_an_order_joins_the_tick_due_now_not_a_past_one(arena):
    # 1 s after the start six ticks are due: they run before the order is queued, so it lands on tick 7.
    arena.call("POST", "/api/solo/local/orders", {"kind": "class", "payload": {"class": "marine"}}, now=101.0)
    assert arena.session.world.tick == 6
    assert [o.kind for o in arena.session._pending] == ["class"]


@pytest.mark.parametrize("request_text", ["", "{not json", "[1, 2]", '"call"'])
def test_handle_answers_a_malformed_request(arena, request_text):
    assert json.loads(arena.handle(request_text))["status"] == 400


def test_odds_are_a_read_that_changes_nothing():
    """The chat's advisor reads `odds` as often as it likes; a game that asks plays exactly like one that doesn't."""
    asks, quiet = Arena(REGIONS), Arena(REGIONS)
    for a in (asks, quiet):
        a.call("POST", "/api/solo", {"name": "t", "unit_class": "tank", "tick_every": 0.25, "seed": SEED}, now=100.0)
    seen = 0
    for step in range(1, 41):
        now = 100.0 + step
        o = asks.call("GET", "/api/solo/local/odds", now=now)
        st = asks.call("GET", "/api/solo/local/state", now=now)
        assert st == quiet.call("GET", "/api/solo/local/state", now=now)  # polled alike: catch-up is lazy
        me = next(u for u in st["units"] if u["user_id"] == st["you"])
        assert o["on_map"] is me["on_map"]
        on_map = {u["user_id"] for u in st["units"] if u["on_map"]}
        assert {x["user"] for x in o["odds"]} == (on_map - {st["you"]} if me["on_map"] else set())
        for x in o["odds"]:
            assert 0 <= x["win"] <= 1 and 0 <= x["lost"] <= 1
        seen += len(o["odds"])
    assert seen, "no units on the map to give odds against"


@pytest.mark.parametrize("key", ["manifest", "outline"])
def test_a_region_path_outside_the_root_is_refused(tmp_path, key):
    root = tmp_path / "data"
    root.mkdir()
    for d in (root, tmp_path):
        (d / "x.json").write_text("{}")
    region = {"id": "x", "title": "X", "manifest": "x.json", "outline": "x.json", "spawns": [[1, 2]]}
    index = root / "regions.json"
    index.write_text(json.dumps({"regions": [region]}))
    assert load_regions(index, root)[0].outline == (root / "x.json").resolve()
    for outside in ("../x.json", str(tmp_path / "x.json")):
        index.write_text(json.dumps({"regions": [{**region, key: outside}]}))
        with pytest.raises(ValueError) as caught:
            load_regions(index, root)
        assert str(caught.value) == f"regions: {outside!r} is outside {root}"


@pytest.mark.parametrize("key", ["manifest", "outline"])
@pytest.mark.parametrize("rel", [".", "", "x.json\\..\\..\\x.json"])
def test_a_region_path_that_safe_join_refuses_is_refused(tmp_path, key, rel):
    """`.` and `` resolve to the root, which `_under` used to accept.

    `x.json\\..\\..\\x.json` is a traversal once `\\` is a `/`. On POSIX the un-normalised string is one filename
    inside the root; a file of that name must still be refused, with the path as it was written.
    """
    root = tmp_path / "data"
    root.mkdir()
    (root / "x.json").write_text("{}")
    literal = root / rel
    if rel == "x.json\\..\\..\\x.json" and literal.parent == root:
        literal.write_text("{}")
    region = {"id": "x", "title": "X", "manifest": "x.json", "outline": "x.json", "spawns": [[1, 2]]}
    index = root / "regions.json"
    index.write_text(json.dumps({"regions": [{**region, key: rel}]}))
    with pytest.raises(ValueError) as caught:
        load_regions(index, root)
    assert str(caught.value) == f"regions: {rel!r} is outside {root}"


def test_a_backslash_in_a_region_path_is_a_slash_before_the_containment_check(tmp_path):
    """`sub\\x.json` is not a filename and not a refusal: `load_regions` normalises `\\` to `/` first."""
    root = tmp_path / "data"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "x.json").write_text('{"ok": true}')
    region = {"id": "x", "title": "X", "manifest": "sub\\x.json", "outline": "sub\\x.json", "spawns": [[1, 2]]}
    index = root / "regions.json"
    index.write_text(json.dumps({"regions": [region]}))
    loaded = load_regions(index, root)
    assert loaded[0].outline == (root / "sub" / "x.json").resolve()
    assert loaded[0].manifest == {"ok": True}


def test_server_new_solo_rejects_client_supplied_seed():
    """Solo seeds are replay-only in the browser bridge; the shared NewSolo model rejects client-supplied seeds."""
    from pydantic import ValidationError

    from atlas_realms.protocol import NewSolo

    with pytest.raises(ValidationError):
        NewSolo(seed=SEED)

    design = (ROOT / "arena" / "DESIGN.md").read_text()
    assert "must never back a scored, competitive, shared, or\nrewarded result" in design
