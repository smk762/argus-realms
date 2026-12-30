// Boots the vendored agent runtime (runtime/, cognizant-ai-labs/agentic-web, Apache-2.0) into the arena's chat panel.
// app.js imports this only when the player opens the chat, so a player who never does loads none of it and sends
// nothing anywhere. Adapted from the agentify-website skill's templates/site.js.
import { confirmReview, discardReview, reviewDetails } from "./actions.js";

const HERE = new URL("./", import.meta.url).href;

// Confirmation words for each action that spends coins. The runtime asks before any "irreversible" action; the
// model can't change which ones those are.
export const DIALOGS = {
  hire: { title: "Hire this bot?", sentence: "The bot takes the job on the next tick and the price leaves your coins.",
    confirm: "Hire", decline: "Don't hire" },
  buy_city: { title: "Buy this city?", sentence: "The city becomes yours on the next tick, at the price then.",
    confirm: "Buy the city", decline: "Don't buy" },
  repair: { title: "Repair this garrison?", sentence: "The garrison is restored on the next tick, as far as your coins go.",
    confirm: "Repair", decline: "Don't repair" },
};

const GREETING = 'Tell me what to do ("go destroy Jackal", "capture Port Nicholson") or ask what to do next. I only give the orders you ask for; anything that costs coins asks you first.';

let engine = null, defaultReview = null;

export async function mount() {
  const status = document.getElementById("chat-status");
  if (!document.querySelector('link[href$="chat/chat.css"]')) {
    const css = document.createElement("link");
    css.rel = "stylesheet";
    css.href = new URL("chat.css", HERE).href;
    document.head.append(css);
  }
  const { boot } = await import("./runtime/index.js");
  const booted = await boot("#agent-app", { originUrl: HERE, sandboxWorkerUrl: new URL("runtime/sandbox-worker.js", HERE).href });
  engine = booted.engine;
  defaultReview = engine.onActionConfirm;
  engine.onActionConfirm = review;
  const needsKey = !engine.mockLLM && (!engine.byokKey || engine.byokKey === "demo");
  status.textContent = needsKey
    ? "Connect a provider, or add your own key, in AI model settings below. Nothing is sent until you do."
    : "";
  if (!needsKey) {
    const first = document.querySelector("#ns-msgs .ns-msg.bot");
    if (first) first.textContent = GREETING;
  }
  return engine;
}

// The arena's own dialog for its coin-spending actions, with the price read from the player's view; anything else
// (there is nothing else in phase 1) gets the runtime's. A bundle of several actions never runs one of these.
export async function review(items) {
  const origin = new URL(document.URL).origin;
  if (items.length > 1 && items.some((it) => it.origin === origin && Object.hasOwn(DIALOGS, it.action))) {
    throw new Error("Nothing ran. Orders that spend coins need their own confirmation: ask for them one at a time.");
  }
  if (items.length === 1 && items[0].origin === origin && Object.hasOwn(DIALOGS, items[0].action)) {
    const content = await dialogContent(items[0]);
    if (content.refusal) throw new Error(content.refusal);
    let ok = false;
    try {
      ok = await new Promise((resolve) => openDialog(content, resolve));
    } catch (e) {
      discardReview(content.reviewId);
      throw e;
    }
    const confirmed = ok ? confirmReview(content.reviewId) : (discardReview(content.reviewId), false);
    document.getElementById("ns-input")?.focus();
    return confirmed;
  }
  return defaultReview(items);
}

export async function dialogContent(item) {
  let details = {};
  try {
    details = (await reviewDetails(item.action, item.arguments)) || {};
  } catch (e) {
    console.error("Could not read the details for the confirmation", e); // the exact call still shows
  }
  return {
    ...DIALOGS[item.action],
    details: details.refusal ? {} : details,
    reviewId: details.reviewId,
    refusal: details.refusal,
    exact: `${item.action} (${item.effect})\n${JSON.stringify(item.arguments, null, 2)}`,
  };
}

function openDialog(content, resolve) {
  const dialog = document.createElement("dialog");
  dialog.className = "chat-review";
  dialog.setAttribute("aria-labelledby", "chat-review-title");
  const heading = document.createElement("h2");
  heading.id = "chat-review-title";
  heading.textContent = content.title;
  heading.tabIndex = -1; // start here: Enter can't activate a heading, so a stray Enter confirms nothing
  heading.autofocus = true;
  const sentence = document.createElement("p");
  sentence.textContent = content.sentence;
  dialog.append(heading, sentence);
  const entries = Object.entries(content.details);
  const exact = document.createElement("details");
  const label = document.createElement("summary");
  label.textContent = "Technical details";
  const pre = document.createElement("pre");
  pre.textContent = content.exact;
  exact.append(label, pre);
  if (entries.length) {
    const list = document.createElement("dl");
    for (const [k, v] of entries) {
      const dt = document.createElement("dt");
      dt.textContent = k;
      const dd = document.createElement("dd");
      dd.textContent = String(v);
      list.append(dt, dd);
    }
    dialog.append(list);
  } else exact.open = true;
  const buttons = document.createElement("div");
  buttons.className = "buttons";
  const yes = document.createElement("button");
  yes.textContent = content.confirm;
  yes.addEventListener("click", () => dialog.close("confirm"));
  const no = document.createElement("button");
  no.textContent = content.decline;
  no.addEventListener("click", () => dialog.close("decline"));
  buttons.append(yes, no);
  dialog.append(exact, buttons);
  let settled = false;
  dialog.addEventListener("close", () => {
    if (settled) return;
    settled = true;
    dialog.remove();
    resolve(dialog.returnValue === "confirm");
  });
  document.body.append(dialog);
  try {
    dialog.showModal();
  } catch (e) {
    dialog.remove();
    throw e;
  }
}
