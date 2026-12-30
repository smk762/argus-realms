// Unit test for get_odds empty-board note: with no user filter, don't blame a specific player.
import { test } from "node:test";
import assert from "node:assert/strict";
import { ACTIONS } from "../src/chat/actions.js";

test("get_odds distinguishes an empty board from a specific absent player", async () => {
  const getOdds = ACTIONS.find((a) => a.name === "get_odds").execute;
  const hadPage = Object.hasOwn(globalThis, "arenaPage");
  const prevPage = globalThis.arenaPage;
  globalThis.arenaPage = {
    running: () => true,
    read: async (verb) => {
      if (verb === "state") return { you: 1, players: [{ id: 1, name: "You" }, { id: 2, name: "Bot" }] };
      if (verb === "odds") return { on_map: true, shielded: false, odds: [] };
      throw new Error(`unexpected verb: ${verb}`);
    },
  };
  try {
    const unfiltered = await getOdds({});
    assert.deepEqual(unfiltered.odds, []);
    assert.equal(unfiltered.note, "there are no enemy units on the map");

    const filtered = await getOdds({ user: 2 });
    assert.deepEqual(filtered.odds, []);
    assert.equal(filtered.note, "that player has no unit on the map");
  } finally {
    if (hadPage) globalThis.arenaPage = prevPage;
    else delete globalThis.arenaPage;
  }
});
