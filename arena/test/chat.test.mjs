// The chat (issue #59, phase 1) end to end without a key: a scripted model drives the vendored runtime's own runner,
// whose website_* tools are the arena's actions (dist/chat/actions.js), which talk to the real rules in Pyodide through
// the same requests the page makes. Needs `python3 build.py` first, like the parity test.
import { test, before } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { loadPyodide } from "pyodide";
import { ScriptedModel } from "./scripted_model.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const dist = join(resolve(here, ".."), "dist");
const chat = join(dist, "chat");
const BASE = "http://127.0.0.1:8120";
const SEED = "cd".repeat(32);
const PLACE = "Port Nicholson";

let py, rt, actions, mount, manifest, network;

// One arena per test, through the bridge's JSON handle, as worker.mjs runs it. The clock is ours: each request is a
// little later than the last, so ticks pass while an action waits for its order's result.
async function arena() {
  py.runPython(`arena = Arena(load_regions(_root / "regions.json", _root))`);
  const handle = py.globals.get("arena").handle;
  let now = 1000;
  const calls = [];
  const call = (method, url, body) => {
    now += 0.4;
    calls.push({ now, method, url, body });
    const r = JSON.parse(handle(JSON.stringify({ op: "call", method, url, body, now })));
    if (r.status !== 200) throw new Error(`${r.status} ${r.body.detail}`);
    return r.body;
  };
  call("POST", "/api/solo", { name: "Tester", unit_class: "barbarian", tick_every: 0.25, seed: SEED });
  const geo = call("GET", "/api/solo/local/hexes");
  const hexes = new Map(geo.features.map((f) => [f.properties.h3, f]));
  // A map label on a playable hex away from the player, as argus-atlas's labels.geojson would give.
  const st = call("GET", "/api/solo/local/state");
  const me = st.units.find((u) => u.user_id === st.you);
  const spot = st.hexes.find((h) => h.playable && h.zone !== "water" && h.owner == null && h.h3 !== me.hex);
  const at = hexes.get(spot.h3).properties;
  // And one on a hex of the map that is under the fog (not playable: its land isn't baked yet).
  const fogged = st.hexes.find((h) => !h.playable && hexes.has(h.h3));
  assert.ok(fogged, "the arena's map has a hex under the fog");
  const fog = hexes.get(fogged.h3).properties;
  const labels = { type: "FeatureCollection", features: [
    { type: "Feature", properties: { name: PLACE, rank: 1 }, geometry: { type: "Point", coordinates: [at.lng, at.lat] } },
    { type: "Feature", properties: { name: "Fogtown", rank: 1 }, geometry: { type: "Point", coordinates: [fog.lng, fog.lat] } },
  ] };
  // window.arenaPage as app.js defines it: reads are the panel's GETs, orders go down submitOrder's one path.
  globalThis.arenaPage = {
    running: () => true,
    read: async (verb, query = "") => call("GET", `/api/solo/local/${verb}${query}`),
    order: async (kind, payload = {}) => {
      try { return { ok: true, ...call("POST", "/api/solo/local/orders", { kind, payload }) }; }
      catch (e) { return { ok: false, reason: e.message }; }
    },
    labelsUrl: () => `data:application/geo+json,${encodeURIComponent(JSON.stringify(labels))}`,
    hexes: () => hexes,
  };
  return { call, calls, hexes, place: spot.h3, fogged: fogged.h3, state: () => call("GET", "/api/solo/local/state") };
}

function registry() {
  const reg = new rt.actions.ActionRegistry();
  actions.registerActions({ register: reg.register.bind(reg, { base: BASE, network: "realms" }) });
  return reg;
}

function ctx(model, confirm) {
  return {
    network, manifest, actions: registry(), baseOrigin: BASE, displayOrigin: new URL(BASE).host,
    trace: new rt.trace.TraceBus(), isTop: true, frontMan: network.findFrontMan(), history: [], llm: model,
    confirmWebsiteActions: confirm,
  };
}

const orders = (calls) => calls.filter((c) => c.url.endsWith("/orders")).map((c) => c.body);

before(async () => {
  assert.ok(readdirSync(dist).includes("arena.json"), "arena/dist is missing: run `python3 build.py` first");
  const cfg = JSON.parse(readFileSync(join(dist, "arena.json"), "utf8"));
  py = await loadPyodide({ indexURL: join(dist, "pyodide") + "/" });
  await py.loadPackage(cfg.packages, { messageCallback: () => {} });
  py.unpackArchive(new Uint8Array(readFileSync(join(dist, cfg.python))), "zip", { extractDir: "/home/pyodide/realms" });
  py.runPython(`
import sys
from pathlib import Path
sys.path.insert(0, "/home/pyodide/realms")
from arena_bridge import Arena, load_regions
_root = Path("/home/pyodide/realms/data")
`);
  const imp = (p) => import(pathToFileURL(join(chat, p)).href);
  rt = { actions: await imp("runtime/actions.js"), kernel: await imp("runtime/kernel.js"), runner: await imp("runtime/runner.js"),
    trace: await imp("runtime/trace.js") };
  actions = await imp("actions.js");
  mount = await imp("mount.js");
  manifest = JSON.parse(readFileSync(join(chat, "agent-manifest.json"), "utf8"));
  network = new rt.kernel.AgentNetwork(JSON.parse(readFileSync(join(chat, "realms.network.json"), "utf8")), "realms");
});

test("every listed tool is a registered local action, and only coin-spending ones ask first", async () => {
  await arena();
  const reg = registry();
  const cat = reg.catalog({ base: BASE, network: "realms" });
  assert.deepEqual(cat.map((a) => a.name).sort(), [...manifest.actions.agentTools].sort());
  for (const a of cat) assert.equal(a.availability, "local-only");
  const asks = cat.filter((a) => a.effect === "irreversible").map((a) => a.name).sort();
  assert.deepEqual(asks, ["buy_city", "hire", "repair"]);
  assert.deepEqual(Object.keys(mount.DIALOGS).sort(), asks);
});

test('"go destroy Jackal": the name resolves, the odds are read, then the unit pursues it', async () => {
  const a = await arena();
  let jackal;
  const model = new ScriptedModel([
    { tool: "website_list_bots", arguments: { name: "jackal" } },
    (m) => { jackal = m.lastResult().result.players[0].id; return { tool: "website_get_odds", arguments: { user: jackal } }; },
    () => ({ tool: "website_pursue", arguments: { user: jackal } }),
    { text: "Chasing Jackal." },
  ]);
  const out = await rt.runner.runAgent(ctx(model), network.findFrontMan(), "go destroy Jackal", null, []);
  assert.match(out.text, /Jackal/);
  const st = a.state();
  assert.equal(st.players.find((p) => p.id === jackal).name, "Jackal");
  const odds = model.toolResults(2).at(-1);
  assert.equal(odds.status, "succeeded");
  assert.equal(odds.result.odds.length, 1);
  assert.ok(odds.result.odds[0].you_win_attacking_pct >= 0 && odds.result.odds[0].you_win_attacking_pct <= 100);
  const pursued = model.toolResults(3).at(-1);
  assert.equal(pursued.status, "succeeded");
  assert.equal(pursued.result.ok, true, JSON.stringify(pursued.result));
  // The same order the player card's "Attack" button sends (app.js: order("pursue", { user: u.user_id })).
  assert.deepEqual(orders(a.calls), [{ kind: "pursue", payload: { user: jackal } }]);
  assert.equal(st.units.find((u) => u.user_id === st.you).pursue, jackal);
});

test(`"let's capture ${PLACE}": the map's name resolves to its hex and the unit walks there`, async () => {
  const a = await arena();
  const model = new ScriptedModel([
    { tool: "website_list_cities", arguments: { name: "port nicholson" } },
    (m) => ({ tool: "website_move", arguments: { to: m.lastResult().result.places[0].h3 } }),
    { text: `Marching on ${PLACE}.` },
  ]);
  await rt.runner.runAgent(ctx(model), network.findFrontMan(), `let's capture ${PLACE}`, null, []);
  const found = model.toolResults(1).at(-1).result.places;
  assert.equal(found.length, 1);
  assert.equal(found[0].h3, a.place);
  assert.equal(model.toolResults(2).at(-1).result.ok, true);
  assert.deepEqual(orders(a.calls), [{ kind: "move", payload: { to: a.place } }]); // the map's "Move here"
  const st = a.state();
  const me = st.units.find((u) => u.user_id === st.you);
  assert.ok(me.path.at(-1) === a.place || me.hex === a.place, "the unit is on its way");
});

test("a name that matches nothing picks nothing and offers the nearest", async () => {
  await arena();
  const miami = await actions.ACTIONS.find((x) => x.name === "list_cities").execute({ name: "Miami" });
  assert.deepEqual(miami.places, []);
  const near = await actions.ACTIONS.find((x) => x.name === "list_cities").execute({ name: "Port Nicolson" });
  assert.deepEqual(near.places, []); // a near miss is not a match
  assert.deepEqual(near.nearest, [PLACE]);
  const jakal = await actions.ACTIONS.find((x) => x.name === "list_bots").execute({ name: "Jakal" });
  assert.deepEqual(jakal.players, []);
  assert.ok(jakal.nearest.includes("Jackal"));
  // A label under the fog is not on the player's map, so it is not offered.
  const fog = await actions.ACTIONS.find((x) => x.name === "list_cities").execute({ name: "Fogtown" });
  assert.deepEqual([fog.places, fog.nearest], [[], []]);
});

test("a label on a hex under the fog is left out, and offered once the hex is playable", async () => {
  const a = await arena();
  const listCities = actions.ACTIONS.find((x) => x.name === "list_cities").execute;
  assert.deepEqual((await listCities({ name: "Fogtown" })).places, []);
  // The same label with the fog lifted from its hex: now it resolves, so the filter, not the label, hid it.
  const read = globalThis.arenaPage.read;
  globalThis.arenaPage.read = async (verb, query) => {
    const r = await read(verb, query);
    if (verb === "state") for (const h of r.hexes) if (h.h3 === a.fogged) h.playable = true;
    return r;
  };
  assert.deepEqual((await listCities({ name: "Fogtown" })).places.map((p) => p.h3), [a.fogged]);
});

test("a label fetch that fails is tried again on the next call, not kept", async () => {
  await arena();
  const url = `${globalThis.arenaPage.labelsUrl()}#retry`; // a URL of its own, so no earlier test's cache answers
  globalThis.arenaPage.labelsUrl = () => url;
  const real = globalThis.fetch;
  let calls = 0;
  globalThis.fetch = (...args) => (++calls === 1 ? Promise.reject(new TypeError("offline")) : real(...args));
  try {
    const listCities = actions.ACTIONS.find((x) => x.name === "list_cities").execute;
    await assert.rejects(listCities({ name: PLACE }), /offline/);
    assert.equal((await listCities({ name: PLACE })).places.length, 1);
  } finally {
    globalThis.fetch = real;
  }
});

test("a failed label fetch still lets the player confirm a city's price, named by its hex", async () => {
  const a = await arena();
  const bot = a.state().players.find((p) => p.bot).id;
  const read = globalThis.arenaPage.read;
  globalThis.arenaPage.read = async (verb, query) => { // a bot's city for sale on the player's map
    const r = await read(verb, query);
    if (verb === "state") {
      r.city_prices = { ...r.city_prices, [a.place]: 12.3 };
      for (const h of r.hexes) if (h.h3 === a.place) h.owner = bot;
    }
    return r;
  };
  const url = `${globalThis.arenaPage.labelsUrl()}#offline`; // a URL of its own, so no earlier test's cache answers
  globalThis.arenaPage.labelsUrl = () => url;
  const real = globalThis.fetch;
  globalThis.fetch = () => Promise.reject(new TypeError("offline"));
  try {
    const d = await actions.reviewDetails("buy_city", { hex: a.place });
    assert.equal(d.City, a.place);
    assert.equal(d.Price, "12.3 coins");
  } finally {
    globalThis.fetch = real;
  }
});

test("get_state reads a player with no unit as unit: null", async () => {
  await arena();
  const read = globalThis.arenaPage.read;
  globalThis.arenaPage.read = async (verb, query) => {
    const r = await read(verb, query);
    if (verb === "state") r.units = r.units.filter((u) => u.user_id !== r.you);
    return r;
  };
  const st = await actions.ACTIONS.find((x) => x.name === "get_state").execute({});
  assert.equal(st.you.unit, null);
});

test("coins are never spent without the player: hidden without a confirmation, nothing sent on a decline", async () => {
  const a = await arena();
  const bot = a.state().players.find((p) => p.bot).id;
  const front = network.getAgentSpec(network.findFrontMan());
  const noConfirm = await rt.runner.buildToolTable(ctx(new ScriptedModel([])), front, [], null);
  assert.ok(!noConfirm.toolByName.has("website_hire"), "an irreversible tool needs a confirmation callback");
  assert.ok(noConfirm.toolByName.has("website_pursue"));
  let asked = 0;
  const model = new ScriptedModel([{ tool: "website_hire", arguments: { bot, kind: "protect" } }, { text: "Not hired." }]);
  await rt.runner.runAgent(ctx(model, async () => { asked += 1; return false; }), network.findFrontMan(), "hire protection", null, []);
  assert.equal(asked, 1);
  assert.equal(model.toolResults(1).at(-1).status, "cancelled");
  assert.deepEqual(orders(a.calls), []);
});

test("the confirmation shows the engine's own prices, and refuses what can't be bought", async () => {
  const a = await arena();
  const st = a.state();
  const bot = st.players.find((p) => p.bot);
  const d = await actions.reviewDetails("hire", { bot: bot.id, kind: "guard" });
  assert.equal(d.Bot, bot.name);
  assert.equal(d.Price, `${st.bots_for_hire[bot.id].quotes.guard.toFixed(1)} coins`);
  assert.match((await actions.reviewDetails("buy_city", { hex: a.place })).refusal, /not for sale/);
  assert.match((await actions.reviewDetails("repair", { hex: a.place })).refusal, /not one of your cities/);
  assert.match((await actions.reviewDetails("hire", { bot: st.you, kind: "guard" })).refusal, /not a bot/);
  // mount.review reads document.URL. Put back whatever was there so later tests don't see a document.
  const previousDocument = globalThis.document;
  const hadDocument = Object.hasOwn(globalThis, "document");
  try {
    globalThis.document = { URL: `${BASE}/` };
    await assert.rejects(mount.review([{ action: "repair", origin: BASE, effect: "irreversible", arguments: { hex: a.place } }]),
      /not one of your cities/);
  } finally {
    if (hadDocument) globalThis.document = previousDocument;
    else delete globalThis.document;
  }
});

test("a coin-spending order carries the price the player confirmed, and none goes without one", async () => {
  const a = await arena();
  const st = a.state();
  const bot = st.players.find((p) => p.bot).id;
  const hire = actions.ACTIONS.find((x) => x.name === "hire").execute;
  const args = { bot, kind: "protect" };
  const unconfirmed = await hire(args);
  assert.equal(unconfirmed.ok, false);
  assert.match(unconfirmed.reason, /not shown a price/);
  assert.deepEqual(orders(a.calls), []);
  const shown = await actions.reviewDetails("hire", args); // what mount.js's dialog does before the player confirms
  assert.equal((await hire(args)).ok, false, "an unconfirmed dialog does not spend");
  assert.equal(actions.confirmReview(shown.reviewId), true);
  await hire({ kind: "protect", bot }); // the same call, its arguments in another order
  const price = st.bots_for_hire[bot].quotes.protect;
  // The same order the hire dialog's button sends (app.js: { bot, kind, ...when(), max_price: price }).
  assert.deepEqual(orders(a.calls), [{ kind: "hire", payload: { bot, kind: "protect", max_price: price } }]);
  assert.equal((await hire(args)).ok, false, "one confirmation pays for one order");
  assert.equal(orders(a.calls).length, 1);
});

test("an order the engine refuses comes back as a refusal, with its reason", async () => {
  await arena();
  const r = await actions.ACTIONS.find((x) => x.name === "move").execute({ to: "8f2830828052d25" });
  assert.equal(r.ok, false);
  assert.equal(r.reason, "unreachable");
});

test("a chat game replays from its orders alone, with no model", async () => {
  const a = await arena();
  const model = new ScriptedModel([
    { tool: "website_list_bots", arguments: { name: "Jackal" } },
    (m) => ({ tool: "website_pursue", arguments: { user: m.lastResult().result.players[0].id } }),
    { tool: "website_mode", arguments: { mode: "double_march" } },
    { text: "Done." },
  ]);
  await rt.runner.runAgent(ctx(model), network.findFrontMan(), "chase Jackal at the double", null, []);
  const want = a.state();
  const recorded = a.calls.slice();
  // The same requests at the same times on a fresh arena: the same game.
  py.runPython(`replay = Arena(load_regions(_root / "regions.json", _root))`);
  const handle = py.globals.get("replay").handle;
  let last;
  for (const c of [...recorded, { ...recorded.at(-1), method: "GET", url: "/api/solo/local/state", body: undefined }]) {
    last = JSON.parse(handle(JSON.stringify({ op: "call", method: c.method, url: c.url, body: c.body, now: c.now })));
  }
  assert.deepEqual(last.body, want);
});

test("every model call stays within a budget the player's key can afford", async () => {
  await arena();
  const model = new ScriptedModel([{ text: "Hello." }]);
  await rt.runner.runAgent(ctx(model, async () => true), network.findFrontMan(), "hi", null, []);
  const sent = model.calls[0];
  const chars = promptChars(sent);
  assert.ok(chars <= 20000, `each model call sends ${chars} characters of prompt and tools`);
});

function promptChars(sent) {
  const messages = (sent.messages || []).reduce((n, m) => {
    const content = m && m.content;
    const text = typeof content === "string" ? content : JSON.stringify(content ?? "");
    return n + text.length;
  }, 0);
  return messages + JSON.stringify(sent.tools ?? []).length;
}
