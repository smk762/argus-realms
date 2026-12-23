import json
import time

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from atlas_realms.api import create_app

READY = [[10, x, y] for x in range(1006, 1013) for y in range(638, 645)]


@pytest.fixture
def client(tmp_path):
    tiles = tmp_path / "tiles"
    (tiles / "antique" / "10" / "1009").mkdir(parents=True)
    (tiles / "antique" / "10" / "1009" / "641.png").write_bytes(b"\x89PNG")
    manifest = {"styles": [{"name": "antique", "patron_only": False}], "ready_chunks": READY,
                "minzoom": 10, "maxzoom": 12, "bounds": [173, -42.5, 176.5, -40], "tile_url": "tiles/{style}/{z}/{x}/{y}.png",
                "attribution": "test"}  # fmt: skip
    (tiles / "manifest.json").write_text(json.dumps(manifest))
    return TestClient(create_app(tiles))


def test_static_and_meta(client):
    assert client.get("/").status_code == 200
    assert client.get("/app.js").status_code == 200
    assert client.get("/tiles/antique/10/1009/641.png").content == b"\x89PNG"
    meta = client.get("/api/meta").json()
    assert "marine" in meta["classes"] and "reaver" in meta["personalities"]


def test_solo_session_flow(client):
    sid = client.post("/api/solo", json={"name": "tester", "unit_class": "tank", "tick_every": 0.25}).json()["id"]
    hexes = client.get(f"/api/solo/{sid}/hexes").json()
    assert len(hexes["features"]) > 50
    target = next(f["properties"]["h3"] for f in hexes["features"] if f["properties"]["zone"] == "land")
    assert client.post(f"/api/solo/{sid}/orders", json={"kind": "move", "payload": {"to": target}}).status_code == 200
    st = client.get(f"/api/solo/{sid}/state").json()
    me = next(u for u in st["units"] if u["user_id"] == st["you"])
    assert me["class"] == "tank" and len(st["players"]) == 9
    assert client.post(f"/api/solo/{sid}/control", json={"paused": True}).json()["paused"] is True


def test_a_session_id_is_an_unguessable_bearer_key(client, monkeypatch):
    """No route binds a game to an address (phones move, NATs share), so the sid is the key: 128 random bits.

    The solo API is local-only (`make preview`) and carries the unrevocable capability in `/api/solo/{sid}/...`;
    any proxy must scrub those paths from logs, and responses set `Referrer-Policy: no-referrer` and `no-store`.
    """
    import base64
    import secrets

    # Length and uniqueness can't show randomness (a padded counter passes both), so check the source too.
    issued, real = [], secrets.token_urlsafe
    monkeypatch.setattr(secrets, "token_urlsafe", lambda n: issued.append(real(n)) or issued[-1])
    created = [client.post("/api/solo", json={}) for _ in range(2)]
    sids = {r.json()["id"] for r in created}
    assert len(sids) == 2 and sids == set(issued)
    for r in created:
        assert r.headers.get("referrer-policy") == "no-referrer"
        assert r.headers.get("cache-control") == "no-store"
    for sid in sids:
        assert len(base64.urlsafe_b64decode(sid + "=" * (-len(sid) % 4))) * 8 >= 128
        st = client.get(f"/api/solo/{sid}/state")
        assert st.status_code == 200
        assert st.headers.get("referrer-policy") == "no-referrer"
        assert st.headers.get("cache-control") == "no-store"
    assert client.get("/").headers.get("referrer-policy") == "no-referrer"
    assert client.get("/api/solo/" + "A" * 22 + "/state").status_code == 404


def test_bad_input(client):
    assert client.post("/api/solo", json={"unit_class": "wizard"}).status_code == 422
    assert client.post("/api/solo", json={"bots": ["nobody"]}).status_code == 422
    assert client.get("/api/solo/nope/state").status_code == 404
    sid = client.post("/api/solo", json={}).json()["id"]
    bad = client.post(f"/api/solo/{sid}/orders", json={"kind": "class", "payload": {"class": "wizard"}})
    assert bad.status_code == 422


def test_patron_perks_are_looks_and_history_only(client):
    free = client.post("/api/solo", json={}).json()["id"]
    assert client.post(f"/api/solo/{free}/looks", json={"shield": "gold"}).status_code == 403
    assert client.post(f"/api/solo/{free}/looks", json={"shield": "plain"}).status_code == 200
    assert client.get(f"/api/solo/{free}/state").json()["history"] is None
    patron = client.post("/api/solo", json={"subscriber": True}).json()["id"]
    assert client.post(f"/api/solo/{patron}/looks", json={"shield": "gold"}).status_code == 200
    st = client.get(f"/api/solo/{patron}/state").json()
    me = next(p for p in st["players"] if p["id"] == st["you"])
    assert me["shield_look"] == "#f2c14e" and st["history"] == []


def test_solo_cap_shares_the_land_out_and_everyone_starts_with_ten_coins(client):
    sid = client.post("/api/solo", json={}).json()["id"]
    st = client.get(f"/api/solo/{sid}/state").json()
    land = sum(1 for h in st["hexes"] if h["zone"] == "land" and h["playable"])
    assert st["hex_cap"] == int(land / len(st["players"]) * 1.68)
    assert all(p["treasury"] == 10 for p in st["players"])
    few = client.post("/api/solo", json={"bots": ["settler"]}).json()["id"]
    assert client.get(f"/api/solo/{few}/state").json()["hex_cap"] == int(land / 2 * 1.68)


def test_a_full_arena_refuses_new_games_instead_of_evicting_live_ones(client, monkeypatch):
    import atlas_realms.api as api

    monkeypatch.setattr(api, "MAX_SESSIONS", 2)
    a = client.post("/api/solo", json={}).json()["id"]
    b = client.post("/api/solo", json={}).json()["id"]
    assert client.post("/api/solo", json={}).status_code == 503
    assert (
        client.get(f"/api/solo/{a}/state").status_code == 200 and client.get(f"/api/solo/{b}/state").status_code == 200
    )
    monkeypatch.setattr(api, "IDLE_SECONDS", 0)  # now both count as idle: the least recently used one goes
    client.get(f"/api/solo/{a}/state")
    c = client.post("/api/solo", json={})
    assert c.status_code == 200
    assert (
        client.get(f"/api/solo/{b}/state").status_code == 404 and client.get(f"/api/solo/{a}/state").status_code == 200
    )


def test_the_bot_roster_is_bounded(client):
    from atlas_realms.bots import PERSONALITIES

    assert client.post("/api/solo", json={"bots": ["settler"] * (len(PERSONALITIES) + 1)}).status_code == 422


def test_one_client_cannot_fill_the_arena(client, monkeypatch):
    import atlas_realms.api as api

    monkeypatch.setattr(api, "MAX_SESSIONS", 3)
    monkeypatch.setattr(api, "MAX_PER_CLIENT", 2)
    first = client.post("/api/solo", json={}).json()["id"]
    second = client.post("/api/solo", json={}).json()["id"]
    client.get(f"/api/solo/{first}/state")  # second is now this client's least recently used game
    third = client.post("/api/solo", json={})
    assert third.status_code == 200  # a new game still starts: it replaces the client's own oldest
    assert client.get(f"/api/solo/{second}/state").status_code == 404
    assert client.get(f"/api/solo/{first}/state").status_code == 200
    other = TestClient(client.app, client=("203.0.113.9", 50000))
    assert other.post("/api/solo", json={}).status_code == 200  # a slot was left for somebody else


def test_a_game_that_is_never_built_costs_the_client_none_of_its_games(client, monkeypatch):
    import atlas_realms.api as api

    monkeypatch.setattr(api, "MAX_PER_CLIENT", 1)
    first = client.post("/api/solo", json={}).json()["id"]

    def broken(*args, **kwargs):
        raise HTTPException(503, "the arena is busy: try again shortly")

    working = api.build_world
    monkeypatch.setattr(api, "build_world", broken)
    assert client.post("/api/solo", json={}).status_code == 503
    assert client.get(f"/api/solo/{first}/state").status_code == 200  # the client's game outlived the failed build

    # The failed build held no slot: the retry builds, and the client still holds exactly one game (its quota).
    monkeypatch.setattr(api, "build_world", working)
    retry = client.post("/api/solo", json={})
    assert retry.status_code == 200
    assert client.get(f"/api/solo/{retry.json()['id']}/state").status_code == 200
    assert client.get(f"/api/solo/{first}/state").status_code == 404  # one slot: the new game took the old one's


def test_world_health_is_starting_until_every_region_is_ready_then_only_degraded(monkeypatch):
    """503 only until the regions are prepared: after that a database restart must not take the API out of service."""
    import atlas_realms.api as api

    up = {"cook-strait"}

    def region_ready(region):
        if region not in up:
            raise ConnectionError("host=db password=hunter2")
        return True

    monkeypatch.setattr(api, "region_ready", region_ready)
    monkeypatch.setattr(api, "READY_POLL", 0.02)
    with TestClient(api.create_world_app(["cook-strait", "iceland"])) as client:
        r = client.get("/health")
        assert r.status_code == 503 and r.json()["status"] == "starting"
        assert r.json()["regions"] == ["cook-strait", "iceland"]
        up.add("iceland")
        deadline = time.monotonic() + 5
        while client.get("/health?checks=0").status_code != 200:
            assert time.monotonic() < deadline, "regions were not ready before the deadline"
            time.sleep(0.02)
        up.discard("iceland")
        # install_health caches a region's check (10s); the readiness poller does not clear it.
        # Wait until this request sees iceland down, instead of racing that refresh.
        deadline = time.monotonic() + 12
        r = client.get("/health")
        while r.json()["checks"]["iceland"]["ok"]:
            assert time.monotonic() < deadline, "iceland stayed ok after discard"
            time.sleep(0.02)
            r = client.get("/health")
        assert r.status_code == 200 and r.json()["status"] == "degraded"
        checks = r.json()["checks"]
        assert checks["cook-strait"]["ok"] and not checks["iceland"]["ok"]
        assert "hunter2" not in r.text
        assert client.get("/health?checks=0").json()["checks"] == {}


def test_odds_route(client):
    sid = client.post("/api/solo", json={}).json()["id"]
    o = client.get(f"/api/solo/{sid}/odds").json()
    assert set(o) == {"tick", "on_map", "shielded", "odds"}
