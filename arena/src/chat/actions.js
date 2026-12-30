// The arena's site actions: what the chat's agent may read and do, each a thin wrapper over a request the page's own
// panel already makes (window.arenaPage, set up by app.js). No rule lives here: the engine prices, validates and
// refuses; this file only names things, reads the player's own view, and submits orders down the panel's one path.
//
// agent-manifest.json loads this module ("actions.module"); every name in "actions.agentTools" becomes a model tool
// called website_<name> (the vendored runtime's runner.js). "read" and "write" run at once; "irreversible" (anything
// that spends coins) waits for the player in mount.js's dialog, a mark the model can't change.

const page = () => {
  const p = globalThis.arenaPage;
  if (!p || !p.running()) throw new Error("no game is running");
  return p;
};

// How long a write waits for its tick to report the engine's answer before saying it's queued. Paused games never
// tick, so this is short; the player sees the order land either way.
export const RESULT_WAIT_MS = 6000;
const POLL_MS = 250;

// -- names ------------------------------------------------------------------------------------------------------
// Names are matched against what is on the map, never guessed: exact (ignoring case, accents and punctuation), else
// nothing, with the closest names offered. The model is told to act only on a single exact match.

export function normalize(s) {
  return String(s ?? "")
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim()
    .replace(/^the /, "");
}

function distance(a, b) {
  const row = Array.from({ length: b.length + 1 }, (_, i) => i);
  for (let i = 1; i <= a.length; i++) {
    let prev = row[0];
    row[0] = i;
    for (let j = 1; j <= b.length; j++) {
      const cur = row[j];
      row[j] = Math.min(row[j] + 1, row[j - 1] + 1, prev + (a[i - 1] === b[j - 1] ? 0 : 1));
      prev = cur;
    }
  }
  return row[b.length];
}

// `items` have a `name`; returns {exact, nearest}: every item whose name matches exactly, else up to five close ones.
export function match(query, items, limit = 5) {
  const q = normalize(query);
  const exact = items.filter((it) => normalize(it.name) === q);
  if (exact.length || !q) return { exact, nearest: [] };
  const scored = items
    .map((it) => {
      const n = normalize(it.name);
      const d = n.includes(q) || q.includes(n) ? Math.abs(n.length - q.length) / 100 : distance(q, n) / Math.max(q.length, n.length);
      return { it, d };
    })
    .filter((x) => x.d <= 0.5)
    .sort((a, b) => a.d - b.d || String(a.it.name).localeCompare(String(b.it.name)));
  return { exact: [], nearest: scored.slice(0, limit).map((x) => x.it) };
}

// -- the player's view ------------------------------------------------------------------------------------------

async function state() {
  return page().read("state");
}

function namesOf(st) {
  return new Map(st.players.map((p) => [p.id, p.name]));
}

function mins(n) {
  return n == null ? null : Math.max(0, Math.round(n));
}

// Map place names (argus-atlas labels, drawn on the player's map) onto the playable hexes they sit in. Labels under the
// fog name land the player can't see or reach, so they're left out, as the map hides them.
let labelCache = null;
async function labels() {
  const p = page();
  const url = p.labelsUrl();
  if (!url) return [];
  if (!labelCache || labelCache.url !== url) {
    // Only a good answer is kept: a failed or refused fetch is forgotten, so the next call tries again.
    const entry = { url };
    const forget = () => { if (labelCache === entry) labelCache = null; };
    entry.features = fetch(url)
      .then((r) => (r.ok ? r.json() : (forget(), { features: [] })))
      .then((g) => g.features || [])
      .catch((e) => { forget(); throw e; });
    labelCache = entry;
  }
  return labelCache.features;
}

function inRing(pt, ring) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i], [xj, yj] = ring[j];
    if (yi > pt[1] !== yj > pt[1] && pt[0] < ((xj - xi) * (pt[1] - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

function hexAt(hexes, lng, lat) {
  for (const [h3, f] of hexes) {
    if (inRing([lng, lat], f.geometry.coordinates[0])) return h3;
  }
  return null;
}

// Every named place the player can see: map labels in playable hexes and the player's own named cities.
async function places(st) {
  const names = namesOf(st);
  const byHex = new Map(st.hexes.map((h) => [h.h3, h]));
  const hexes = page().hexes();
  const out = [];
  for (const f of await labels()) {
    const name = f.properties && f.properties.name;
    if (!name || f.geometry?.type !== "Point") continue;
    const [lng, lat] = f.geometry.coordinates;
    const h3 = hexAt(hexes, lng, lat);
    const h = h3 && byHex.get(h3);
    if (h && h.playable) out.push(place(name, h, st, names));
  }
  for (const c of st.cities) {
    if (c.name && !out.some((p) => p.h3 === c.h3 && normalize(p.name) === normalize(c.name))) {
      out.push(place(c.name, byHex.get(c.h3), st, names));
    }
  }
  return out;
}

function place(name, h, st, names) {
  const price = st.city_prices[h.h3];
  return {
    name,
    h3: h.h3,
    zone: h.zone,
    owner: h.owner == null ? null : h.owner === st.you ? "you" : names.get(h.owner),
    owner_id: h.owner,
    garrison: h.garrison,
    for_sale_coins: price ?? null,
  };
}

function unitView(u, names, st) {
  if (!u) return null;
  return {
    hex: u.hex,
    on_map: u.on_map,
    hp: u.hp,
    shield: u.shield,
    class: u.class,
    mode: u.mode,
    kills: u.kills,
    veteran: u.veteran,
    respawn_in_min: u.on_map ? null : mins(u.respawn_in),
    pursuing: u.pursue == null ? null : names.get(u.pursue) ?? u.pursue,
    hunting: u.hunting,
    moving_to: u.path && u.path.length ? u.path[u.path.length - 1] : null,
  };
}

function playerView(p, st, names) {
  const u = st.units.find((x) => x.user_id === p.id);
  const hire = st.bots_for_hire[p.id];
  return {
    id: p.id,
    name: p.name,
    bot: p.bot,
    personality: p.personality,
    hexes: p.hexes,
    coins: p.treasury,
    nemesis: p.nemesis ? (p.nemesis.kind === "clan" ? `clan ${p.nemesis.id}` : names.get(p.nemesis.id)) : null,
    unit: unitView(u, names, st),
    hire_quotes_coins: hire ? hire.quotes : null,
    hire_free_in_min: hire ? mins(hire.free_in) : null,
  };
}

// -- reads ------------------------------------------------------------------------------------------------------

async function getState() {
  const st = await state();
  const names = namesOf(st);
  const me = st.players.find((p) => p.id === st.you);
  const unit = st.units.find((u) => u.user_id === st.you);
  const recent = Object.entries(st.results).slice(-5).map(([id, result]) => ({ order_id: Number(id), result }));
  return {
    tick: st.tick,
    paused: st.paused,
    you: {
      id: me.id,
      name: me.name,
      coins: me.treasury,
      hexes: me.hexes,
      hex_cap: st.hex_cap,
      nemesis: me.nemesis ? (me.nemesis.kind === "clan" ? `clan ${me.nemesis.id}` : names.get(me.nemesis.id)) : null,
      nemesis_change_in_min: mins(me.nemesis_ready_in),
      targeted_by: me.targeted_by.map((id) => names.get(id)),
      unit: unit ? { ...unitView(unit, names, st), shield_max: unit.shield_max, shield_left_min: mins(unit.shield_left),
        shield_ready_in_min: mins(unit.shield_ready_in), hunt_left_min: mins(unit.hunt_left) } : null,
    },
    standing_on: st.capture,
    your_cities: st.cities.map((c) => ({
      name: c.name, h3: c.h3, capital: c.capital, income_per_hour: c.income_per_hour, garrison: c.garrison,
      garrison_max: c.garrison_max, repair_cost_coins: c.repair_cost,
      besieged_by: c.besieged_by == null ? null : names.get(c.besieged_by), capture_progress: c.capture_progress,
    })),
    your_contracts: st.contracts
      .filter((c) => c.hirer === st.you || c.target === st.you)
      .map((c) => ({ id: c.id, bot: names.get(c.bot), kind: c.kind, status: c.status, price_coins: c.price,
        hirer: names.get(c.hirer), target: c.target == null ? null : names.get(c.target),
        starts_in_min: mins(c.starts_in), ends_in_min: mins(c.ends_in) })),
    recent_order_results: recent,
  };
}

async function listBots(args) {
  const st = await state();
  const names = namesOf(st);
  const all = st.players.filter((p) => p.id !== st.you).map((p) => playerView(p, st, names));
  if (!args.name) return { players: all };
  const { exact, nearest } = match(args.name, all);
  return exact.length ? { players: exact } : { players: [], no_match: args.name, nearest: nearest.map((p) => p.name) };
}

async function listCities(args) {
  const st = await state();
  const all = await places(st);
  if (!args.name) {
    // The whole map is long: the named places that are cities or someone's, plus what's for sale.
    const shown = all.filter((p) => p.zone === "city" || p.owner_id != null || p.for_sale_coins != null);
    return { places: shown, named_places_on_map: all.length, labels: page().labelsUrl() ? "map" : "none on this map build" };
  }
  const { exact, nearest } = match(args.name, all);
  return exact.length ? { places: exact } : { places: [], no_match: args.name, nearest: nearest.map((p) => p.name) };
}

async function getOdds(args) {
  const [st, o] = await Promise.all([state(), page().read("odds")]);
  const names = namesOf(st);
  let rows = o.odds.map((x) => ({ name: names.get(x.user), user: x.user, hex: x.hex, hp: x.hp, shield: x.shield,
    you_win_attacking_pct: Math.round(x.win * 100), they_win_attacking_you_pct: Math.round(x.lost * 100) }));
  if (args.user != null) rows = rows.filter((r) => r.user === args.user);
  return {
    your_unit_on_map: o.on_map,
    you_are_shielded: o.shielded,
    odds: rows,
    note: o.on_map
      ? (rows.length ? undefined : args.user != null ? "that player has no unit on the map" : "there are no enemy units on the map")
      : "your unit is respawning",
  };
}

async function getQuote(args) {
  const st = await state();
  const names = namesOf(st);
  const q = st.bots_for_hire[args.bot];
  if (!q) return { ok: false, reason: `${names.get(args.bot) ?? `Player ${args.bot}`} is not a bot you can hire.` };
  const me = st.players.find((p) => p.id === st.you);
  return { bot: names.get(args.bot), quotes_coins: q.quotes, free_in_min: mins(q.free_in), your_coins: me.treasury,
    price_factor: st.price_factor };
}

async function getCityPrice(args) {
  const st = await state();
  const price = st.city_prices[args.hex];
  if (price == null) return { ok: false, reason: "That hex is not a bot's city, so it is not for sale." };
  const h = st.hexes.find((x) => x.h3 === args.hex);
  const me = st.players.find((p) => p.id === st.you);
  return { hex: args.hex, owner: namesOf(st).get(h.owner), price_coins: price, your_coins: me.treasury };
}

async function getNews() {
  const st = await state();
  return page().read("report", `?since=${Math.max(0, st.tick - 360)}`);
}

// -- writes -----------------------------------------------------------------------------------------------------
// Each submits one order down the panel's path, then waits briefly for the tick that applies it and reports the
// engine's own answer ("ok", "ok: contract broken", "unreachable", "can't attack while shielded", ...).

export async function submit(kind, payload) {
  const p = page();
  const sent = await p.order(kind, payload);
  if (!sent.ok) return { ok: false, reason: sent.reason };
  const until = Date.now() + RESULT_WAIT_MS;
  while (Date.now() < until) {
    const st = await p.read("state");
    const result = st.results[String(sent.id)];
    if (result !== undefined) {
      return result === "ok" || result.startsWith("ok: ")
        ? { ok: true, order_id: sent.id, kind, result }
        : { ok: false, order_id: sent.id, kind, reason: result };
    }
    if (st.paused) return { ok: true, order_id: sent.id, kind, result: "queued: the game is paused, it applies when it resumes" };
    await new Promise((r) => setTimeout(r, POLL_MS));
  }
  return { ok: true, order_id: sent.id, kind, result: "queued: it applies on the next tick" };
}

const H3 = { type: "string", minLength: 15, maxLength: 15, description: "A hex id (h3) from website_list_cities or website_get_state." };
const USER = { type: "integer", minimum: 0, maximum: 64, description: "A player's id from website_list_bots." };
const NONE = { type: "object", properties: {}, additionalProperties: false };

function obj(properties, required = Object.keys(properties)) {
  return { type: "object", properties, required, additionalProperties: false };
}

export const ACTIONS = [
  {
    name: "get_state",
    effect: "read",
    description: "Read the player's own position: coins, hexes, unit (hex, HP, shield, mode, what it is pursuing), cities (garrison, repair cost, sieges), contracts, and the results of recent orders. Call it at the start of each turn that needs it; the player can also play on the map.",
    inputSchema: NONE,
    execute: getState,
  },
  {
    name: "list_bots",
    effect: "read",
    description: "List the other players (bots) with their id, personality, land, coins, unit and hire quotes. With name, return only an exact match; if none, players is empty and nearest lists close names. Use it to turn a name the player said into a user id.",
    inputSchema: obj({ name: { type: "string", maxLength: 60, description: "A player's name as the player said it." } }, []),
    execute: listBots,
  },
  {
    name: "list_cities",
    effect: "read",
    description: "List named places on the map the player can see: hex id, zone, owner, garrison, and price if a bot's city is for sale. With name, return only an exact match; if none, places is empty and nearest lists close names. Use it to turn a place name into a hex id.",
    inputSchema: obj({ name: { type: "string", maxLength: 80, description: "A place name as the player said it." } }, []),
    execute: listCities,
  },
  {
    name: "get_odds",
    effect: "read",
    description: "The player's chance to win outright attacking each unit on the map, and its chance attacking them, as the engine fights it. Optional user narrows to one player. Call it before advising or starting a fight.",
    inputSchema: obj({ user: USER }, []),
    execute: getOdds,
  },
  {
    name: "get_quote",
    effect: "read",
    description: "Current prices to hire a bot as mercenary (merc), guard or protection (protect), and when it is free.",
    inputSchema: obj({ bot: USER }),
    execute: getQuote,
  },
  {
    name: "get_city_price",
    effect: "read",
    description: "Current price to buy a bot's city.",
    inputSchema: obj({ hex: H3 }),
    execute: getCityPrice,
  },
  {
    name: "get_news",
    effect: "read",
    description: "The news desk's report of the last six game hours: battles, captures, bounties.",
    inputSchema: NONE,
    execute: getNews,
  },
  {
    name: "move",
    effect: "write",
    description: "Walk the player's unit to a hex. Entering an enemy city besieges it; an empty hex is claimed. Replaces a pursuit or hunt. Returns the engine's result.",
    inputSchema: obj({ to: H3 }),
    execute: (a) => submit("move", { to: a.to }),
  },
  {
    name: "pursue",
    effect: "write",
    description: "Chase another player's unit, re-pathing each tick, until it falls or another move or cancel replaces it. Returns the engine's result.",
    inputSchema: obj({ user: USER }),
    execute: (a) => submit("pursue", { user: a.user }),
  },
  {
    name: "hunt",
    effect: "write",
    description: "Turn hunting the player's nemesis on or off (limited minutes a game day).",
    inputSchema: obj({ on: { type: "boolean", description: "true to start hunting, false to stop." } }),
    execute: (a) => submit("hunt", { on: a.on }),
  },
  {
    name: "nemesis",
    effect: "write",
    description: "Set the player's nemesis to a player (user) or clan, or clear it with neither. Only subscribers may; it changes once a game day.",
    inputSchema: obj({ user: USER, clan: { type: "integer", minimum: 0, maximum: 64, description: "A clan id." } }, []),
    execute: (a) => submit("nemesis", a.user != null ? { user: a.user } : a.clan != null ? { clan: a.clan } : {}),
  },
  {
    name: "shield",
    effect: "write",
    description: "Raise or drop the shield. A shielded unit can't attack. Limited hours a game day, with a cooldown.",
    inputSchema: obj({ on: { type: "boolean", description: "true to raise, false to drop." } }),
    execute: (a) => submit("shield", { on: a.on }),
  },
  {
    name: "mode",
    effect: "write",
    description: "Set the unit's mode: none (walk), double_march (faster, tiring) or heal.",
    inputSchema: obj({ mode: { type: "string", enum: ["none", "double_march", "heal"], description: "The mode." } }),
    execute: (a) => submit("mode", { mode: a.mode }),
  },
  {
    name: "class",
    effect: "write",
    description: "Swap the unit's class. Classes are free; a swap has a cooldown.",
    inputSchema: obj({ class: { type: "string", maxLength: 24, description: "A class name from the game." } }),
    execute: (a) => submit("class", { class: a.class }),
  },
  {
    name: "cancel",
    effect: "write",
    description: "Stop: clear the unit's path, pursuit and hunt.",
    inputSchema: NONE,
    execute: () => submit("cancel", {}),
  },
  {
    name: "hire",
    effect: "irreversible",
    description: "Hire a bot, paying coins: merc (hunts the player's nemesis, or target), guard, or protect. Read the price with website_get_quote first. The browser asks the player to confirm.",
    inputSchema: obj({
      bot: USER,
      kind: { type: "string", enum: ["merc", "guard", "protect"], description: "The service." },
      target: { ...USER, description: "For merc: the player id to hunt instead of the nemesis." },
    }, ["bot", "kind"]),
    execute: (a) => paid("hire", a, { bot: a.bot, kind: a.kind, ...(a.kind === "merc" && a.target != null ? { target: a.target } : {}) }),
  },
  {
    name: "buy_city",
    effect: "irreversible",
    description: "Buy a bot's city, paying coins. Read the price with website_get_city_price first. The browser asks the player to confirm.",
    inputSchema: obj({ hex: H3 }),
    execute: (a) => paid("buy_city", a, { hex: a.hex }),
  },
  {
    name: "repair",
    effect: "irreversible",
    description: "Repair one of the player's cities' garrison, paying its repair cost (see website_get_state). The browser asks the player to confirm.",
    inputSchema: obj({ hex: H3 }),
    execute: (a) => paid("repair", a, { hex: a.hex }),
  },
];

// Each confirmation dialog gets its own unforgeable reviewId so overlapping reviews for the same action and arguments
// never overwrite or discard one another's price. Only a review explicitly confirmed by mount.js (confirmReview) moves
// into approvedPrices; paid() consumes exclusively from approvedPrices so an open/unconfirmed dialog can never spend.
const MAX_PENDING_REVIEWS = 64;
const MAX_APPROVED_PER_KEY = 16;
const APPROVED_TTL_MS = 30_000;
const pendingReviews = new Map(); // symbol -> { key, price }
const approvedPrices = new Map(); // key -> Array<{ price, confirmedAt }>
const callKey = (action, args) =>
  `${action} ${JSON.stringify(Object.entries(args || {}).filter(([, v]) => v !== undefined).sort(([a], [b]) => (a < b ? -1 : 1)))}`;
const isValidPrice = (price) => typeof price === "number" && Number.isFinite(price) && price >= 0;

function pruneApproved(key, now = Date.now()) {
  const queue = approvedPrices.get(key);
  if (!queue) return null;
  const fresh = queue.filter((e) => now - e.confirmedAt <= APPROVED_TTL_MS);
  if (!fresh.length) {
    approvedPrices.delete(key);
    return null;
  }
  if (fresh.length !== queue.length) approvedPrices.set(key, fresh);
  return fresh;
}

function recordReview(details, action, args, price) {
  if (!isValidPrice(price)) return { refusal: "Could not read a valid price to confirm." };
  if (pendingReviews.size >= MAX_PENDING_REVIEWS) {
    pendingReviews.delete(pendingReviews.keys().next().value);
  }
  const id = Symbol("review");
  pendingReviews.set(id, { key: callKey(action, args), price });
  Object.defineProperty(details, "reviewId", { value: id });
  return details;
}

async function paid(action, args, payload) {
  const key = callKey(action, args);
  const approved = pruneApproved(key);
  let price;
  if (approved && approved.length) {
    price = approved.shift().price;
    if (!approved.length) approvedPrices.delete(key);
  }
  if (!isValidPrice(price)) {
    return { ok: false, reason: "Nothing was spent: the player was not shown a price to confirm." };
  }
  return submit(action, { ...payload, max_price: price });
}

export function registerActions(actions) {
  for (const a of ACTIONS) actions.register(a);
}

// The player confirmed this specific dialog: bind its price to the next matching paid() call.
export function confirmReview(id) {
  if (typeof id !== "symbol") return false;
  const entry = pendingReviews.get(id);
  if (!entry) return false;
  pendingReviews.delete(id);
  if (!isValidPrice(entry.price)) return false;
  const now = Date.now();
  for (const k of approvedPrices.keys()) pruneApproved(k, now);
  if (!approvedPrices.has(entry.key) && approvedPrices.size >= MAX_PENDING_REVIEWS) {
    approvedPrices.delete(approvedPrices.keys().next().value);
  }
  const queue = approvedPrices.get(entry.key) || [];
  if (queue.length >= MAX_APPROVED_PER_KEY) queue.shift();
  queue.push({ price: entry.price, confirmedAt: now });
  approvedPrices.set(entry.key, queue);
  return true;
}

// The player said no: forget only that dialog's pending review (or by action+args for legacy callers).
export function discardReview(idOrAction, args) {
  if (idOrAction == null) return;
  if (typeof idOrAction === "symbol") {
    pendingReviews.delete(idOrAction);
    return;
  }
  if (typeof idOrAction !== "string") return;
  const key = callKey(idOrAction, args);
  for (const [id, entry] of pendingReviews) {
    if (entry.key === key) pendingReviews.delete(id);
  }
  approvedPrices.delete(key);
}

// What the confirmation dialog shows for a coin-spending action, read from the player's own view (mount.js). A call
// that can't go through returns {refusal}, and no dialog opens.
export async function reviewDetails(action, args) {
  const st = await state();
  const names = namesOf(st);
  const me = st.players.find((p) => p.id === st.you);
  const coins = `${me.treasury.toFixed(1)} coins`;
  if (action === "hire") {
    const q = st.bots_for_hire[args.bot];
    if (!q) return { refusal: `${names.get(args.bot) ?? `Player ${args.bot}`} is not a bot you can hire.` };
    const price = q.quotes?.[args.kind];
    if (!isValidPrice(price)) return { refusal: "Could not read a valid price to confirm." };
    const what = { merc: "Mercenary (15 min)", guard: "Guard (1 h)", protect: "Protection (24 h)" }[args.kind];
    const d = { Bot: names.get(args.bot), Service: what, Price: `${price.toFixed(1)} coins`, "You have": coins };
    if (args.kind === "merc") {
      const n = me.nemesis && me.nemesis.kind === "user" ? names.get(me.nemesis.id) : null;
      d.Target = args.target != null ? names.get(args.target) ?? `Player ${args.target}` : n ? `${n} (your nemesis)` : "your nemesis";
    }
    if (q.free_in > 0 && args.kind !== "protect") d.Starts = `in ${mins(q.free_in)} min (busy)`;
    return recordReview(d, action, args, price);
  }
  if (action === "buy_city") {
    const price = st.city_prices[args.hex];
    if (price == null) return { refusal: "That hex is not a bot's city, so it is not for sale." };
    if (!isValidPrice(price)) return { refusal: "Could not read a valid price to confirm." };
    const h = st.hexes.find((x) => x.h3 === args.hex);
    // The label only names the city: a failed fetch shows its hex instead of blocking the purchase.
    const named = (await places(st).catch(() => [])).find((p) => p.h3 === args.hex);
    const d = { City: named ? named.name : args.hex, From: names.get(h.owner), Price: `${price.toFixed(1)} coins`, "You have": coins };
    return recordReview(d, action, args, price);
  }
  if (action === "repair") {
    const c = st.cities.find((x) => x.h3 === args.hex);
    if (!c) return { refusal: "That hex is not one of your cities." };
    if (!(c.repair_cost > 0)) return { refusal: `${c.name || "That city"}'s garrison is already full.` };
    if (!isValidPrice(c.repair_cost)) return { refusal: "Could not read a valid price to confirm." };
    const d = { City: c.name || args.hex, Garrison: `${c.garrison} / ${c.garrison_max}`, Fee: `${c.repair_cost.toFixed(1)} coins`, "You have": coins };
    return recordReview(d, action, args, c.repair_cost);
  }
  return {};
}
