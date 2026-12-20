// Bombadil specification for the solo arena (#89): a browser is driven around the built game at random (clicks,
// typing, scrolling, resizing to a phone, reloading) and every property below is checked in each state it reaches.
// bombadil/run.sh runs it, locally and in CI (.github/workflows/ci.yml, job `bombadil`).
import { always, eventually, next, now } from "@antithesishq/bombadil";
import { isAction } from "@antithesishq/bombadil/actions";
import { actions, extract, registerCustomAction, weighted } from "@antithesishq/bombadil/browser";
import { clicks, inputs, reload, scroll } from "@antithesishq/bombadil/browser/defaults/actions";

export { noUncaughtExceptions, noUnhandledPromiseRejections } from "@antithesishq/bombadil/browser/defaults/properties";

const page = extract((state) => {
  const doc = state.document;
  const win = state.window as Window & { __chatSeen?: boolean };
  const byId = (id: string) => doc.getElementById(id);
  const visible = (el: Element | null) => !!el && (el as HTMLElement).checkVisibility({ checkVisibilityCSS: true });
  const text = (id: string) => byId(id)?.textContent?.trim() ?? "";
  // The chat's files load once it has been opened, and stay loaded after it is closed: remember it for this page load.
  win.__chatSeen ||= visible(byId("chat"));
  const loaded = win.performance.getEntriesByType("resource").map((e) => new URL(e.name));
  const numbers = ["me-hp", "me-coins", "players", "cities-summary", "cities", "contracts"].map(text).join(" ");
  return {
    arena: !!byId("panel"), // not the 404 page
    width: win.innerWidth,
    running: text("clock") !== "",
    choosing: !!doc.querySelector("dialog#start[open]"),
    loaderShown: visible(byId("loader")),
    load: win.performance.timeOrigin,
    chatSeen: win.__chatSeen,
    chatRequests: loaded
      .filter((u) => (u.origin === win.location.origin ? u.pathname.startsWith("/chat/") : !OPEN_ORIGINS.includes(u.origin)))
      .map((u) => u.href),
    hpBar: byId("me-hp-bar")?.style.width ?? "",
    hp: text("me-hp"),
    coins: text("me-coins"),
    badNumber: /NaN|undefined|Infinity/.exec(numbers)?.[0] ?? null,
    pause: text("pause"),
    clock: text("clock"),
    panes: [...doc.querySelectorAll<HTMLElement>(".pane")].filter((p) => !p.hidden).map((p) => p.id),
    toggles: [...doc.querySelectorAll("[aria-expanded][aria-controls]")].filter(visible).map((t) => ({
      id: t.id,
      expanded: t.getAttribute("aria-expanded") === "true",
      shown: visible(byId(t.getAttribute("aria-controls") ?? "")),
    })),
  };
});

// What the page itself loads before anyone opens the chat: MapLibre and the basemap.
const OPEN_ORIGINS = ["https://cdnjs.cloudflare.com", "https://tiles.openfreemap.org"];

type Page = typeof page.current;
const inArena = (check: (p: Page) => boolean) => always(() => !page.current.arena || check(page.current));
const inGame = (check: (p: Page) => boolean) => inArena((p) => !p.running || check(p));

export const hpBarWithinRange = inGame((p) => {
  const pct = /^([\d.]+)%$/.exec(p.hpBar);
  return !!pct && Number(pct[1]) <= 100;
});

export const hpAndCoinsAreNeverNegativeOrBroken = inGame(
  (p) => p.badNumber === null && /^\d/.test(p.coins) && !/-\d/.test(`${p.hp} ${p.coins}`),
);

// Without this, a run in which no game ever starts would pass: everything else holds on a loading page.
export const aGameStarts = eventually(() => page.current.running).within(90, "seconds");

export const loaderHiddenOnceTheGameRuns = always(
  now(() => page.current.arena && page.current.running).implies(next(() => !page.current.running || !page.current.loaderShown)),
);

// The label is the only sign of the paused state: while it offers to resume, the game's clock must stand still.
export const pausedClockStandsStill = always(() => {
  const before = page.current;
  return now(() => before.running && before.pause === "Resume").implies(
    next(() => page.current.load !== before.load || page.current.pause !== "Resume" || page.current.clock === before.clock),
  );
});

export const pauseButtonSaysWhatItDoes = inGame((p) => p.pause === "Pause" || p.pause === "Resume");

export const exactlyOnePane = inArena((p) => p.panes.length === 1 || !p.running);

export const togglesSayWhatTheyShow = inArena((p) => p.toggles.every((t) => t.expanded === t.shown));

export const noChatTrafficBeforeItIsOpened = inArena((p) => p.chatSeen || p.chatRequests.length === 0);

// The links lead off the site, and the chat's own panel signs in at an LLM provider.
const gameClicks = clicks.filter((action) => !isAction(action, "Click") || !action.Click.fingerprint.href);

// To a phone and back: below 640 px the panel is a bottom sheet, with toggles no wider screen shows.
const viewports = actions(() => [
  { SetViewport: page.current.width > 640 ? { width: 390, height: 844 } : { width: 1280, height: 800 } },
]);

// Bombadil stops the page to look at it after every action, and its own "Wait" lasts only a few milliseconds. Leave
// the page alone for a whole second, so the engine can load and the game's clock can move.
const settle = registerCustomAction("settle", async () => {
  await new Promise((resolve) => setTimeout(resolve, 1000));
});
const wait = actions(() => [settle()]);

const play = weighted([
  [120, gameClicks],
  [30, inputs],
  [20, wait],
  [10, scroll],
  [6, viewports],
  [1, reload],
]);

// The rules engine takes a few seconds to load, and a reload in that time starts it again: left to chance, a whole
// run can pass without a game. So wait for it, then for the new-game dialog's Start.
const choose = weighted([
  [3, gameClicks],
  [1, inputs],
]);

export const explore = actions(() => {
  if (page.current.arena && !page.current.running) return (page.current.choosing ? choose : wait).generate();
  return play.generate();
});
