"""The arena chat budget counts every message the model is sent, not only the first."""

import json
import subprocess
from pathlib import Path

CHAT_TEST = Path(__file__).resolve().parents[1] / "arena" / "test" / "chat.test.mjs"

# Load promptChars from the chat test and print its count for the fixture on stdin.
_RUN = r"""
const fs = require("node:fs");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const src = input.src;
const start = src.indexOf("function promptChars");
if (start < 0) {
  console.error("function promptChars is missing");
  process.exit(2);
}
let i = src.indexOf("{", start);
let depth = 0;
let quote = null;
let escape = false;
let end = -1;
for (; i < src.length; i++) {
  const c = src[i];
  if (quote) {
    if (escape) escape = false;
    else if (c === "\\") escape = true;
    else if (c === quote) quote = null;
    continue;
  }
  if (c === '"' || c === "'" || c === "`") {
    quote = c;
    continue;
  }
  if (c === "{") depth++;
  else if (c === "}") {
    depth--;
    if (depth === 0) {
      end = i + 1;
      break;
    }
  }
}
if (end < 0) {
  console.error("function promptChars is unclosed");
  process.exit(3);
}
const promptChars = new Function(`${src.slice(start, end)}\nreturn promptChars;`)();
process.stdout.write(String(promptChars(input.sent)));
"""


def _prompt_chars(src: str, sent: dict) -> int:
    done = subprocess.run(
        ["node", "-e", _RUN],
        input=json.dumps({"src": src, "sent": sent}),
        capture_output=True,
        text=True,
        check=True,
    )
    return int(done.stdout)


def test_the_prompt_budget_sums_every_message() -> None:
    text = CHAT_TEST.read_text()
    # The chat test must still measure the prompt it actually sent.
    assert "const chars = promptChars(sent);" in text
    assert "function promptChars" in text

    messages = [
        {"content": "alpha"},
        {"content": "bravo-bravo"},
        {"content": "charlie"},
    ]
    tools: list[dict] = []
    got = _prompt_chars(text, {"messages": messages, "tools": tools})
    message_lengths = [len(m["content"]) for m in messages]
    # promptChars also counts JSON.stringify(tools); "[]" is two characters.
    tools_length = len(json.dumps(tools, separators=(",", ":")))
    assert got == sum(message_lengths) + tools_length
    # A counter that kept only the first message would not reach this total.
    assert sum(message_lengths) > message_lengths[0]
