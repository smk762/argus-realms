// A look at the chat panel in Chromium under the built CSP (local only, like playtest.mjs): nothing of the chat loads
// before it opens, it boots with no CSP violation and no request off this origin, and screenshots for review.
//
//   python3 build.py && node scripts/serve.mjs dist 8120 &
//   node test/chat-look.mjs [http://127.0.0.1:8120/] [screenshot dir]
import { chromium } from "playwright";
import { mkdirSync } from "node:fs";
import { join } from "node:path";

const url = process.argv[2] || "http://127.0.0.1:8120/";
const shots = process.argv[3] || "review";
mkdirSync(shots, { recursive: true });
const problems = [];
const check = (ok, what) => { console.log(`${ok ? "ok  " : "FAIL"} ${what}`); if (!ok) problems.push(what); };
const origin = new URL(url).origin;
const MAP_HOSTS = ["tiles.openfreemap.org", "cdnjs.cloudflare.com"]; // the game's own basemap and MapLibre

const browser = await chromium.launch({ executablePath: process.env.CHROME || undefined });
for (const [name, opts] of [
  ["desktop", { viewport: { width: 1440, height: 900 } }],
  ["390", { viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true }],
]) {
  const page = await (await browser.newContext({ ...opts, reducedMotion: "reduce" })).newPage();
  const off = [], chat = [];
  page.on("console", (m) => { if (m.type() === "error") problems.push(`${name} console: ${m.text()}`); });
  page.on("pageerror", (e) => problems.push(`${name} page error: ${e.message}`));
  page.on("response", (r) => { if (r.status() >= 400) problems.push(`${name}: ${r.status()} ${r.url()}`); });
  page.on("request", (r) => {
    const u = new URL(r.url());
    if (u.protocol.startsWith("http") && u.origin !== origin && !MAP_HOSTS.includes(u.hostname)) off.push(r.url());
    if (u.pathname.includes("/chat/")) chat.push(r.url());
  });
  await page.goto(url);
  await page.waitForSelector("dialog#start[open]", { timeout: 120_000 });
  await page.fill("input[name=name]", "Tester");
  await page.click("#start-form button[type=submit]");
  await page.waitForFunction(() => window.arenaPage && window.arenaPage.running());
  await page.waitForTimeout(1500);
  check(chat.length === 0, `${name}: nothing of the chat loads before it opens`);
  if (name === "390") await page.click("#options-toggle");
  await page.click("#chat-open");
  await page.waitForSelector("#agent-app .ns-chat", { timeout: 20_000 });
  await page.waitForTimeout(1000);
  await page.screenshot({ path: join(shots, `chat-${name}.png`) });
  check(await page.isVisible("#ns-input"), `${name}: the chat input is visible`);
  const settings = page.locator("#agent-app summary", { hasText: /settings/i }).first();
  if (await settings.count()) {
    await settings.click();
    await page.waitForTimeout(400);
    await page.screenshot({ path: join(shots, `chat-${name}-settings.png`) });
  } else problems.push(`${name}: no AI model settings summary found`);
  check(off.length === 0, `${name}: no request off this origin with no key (${off.join(", ")})`);
  await page.context().close();
}
await browser.close();
for (const p of problems) console.log(`FAIL ${p}`);
process.exit(problems.length ? 1 : 0);
