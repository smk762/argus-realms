// The local dev server (scripts/serve.mjs): a bad request gets a 400 and the server keeps serving.
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const serve = join(resolve(dirname(fileURLToPath(import.meta.url)), ".."), "scripts", "serve.mjs");

test("a malformed percent-escape is a 400, and the server keeps serving", async () => {
  const root = mkdtempSync(join(tmpdir(), "arena-serve-"));
  writeFileSync(join(root, "index.html"), "<p>ok</p>");
  const port = 20000 + Math.floor(Math.random() * 20000);
  const server = spawn(process.execPath, [serve, root, String(port)], { stdio: ["ignore", "pipe", "inherit"] });
  try {
    await new Promise((ok, fail) => {
      server.stdout.on("data", (d) => String(d).includes("arena:") && ok());
      server.on("exit", (code) => fail(new Error(`serve.mjs exited with ${code}`)));
    });
    for (const bad of ["/%E0", "/%"]) assert.equal((await fetch(`http://127.0.0.1:${port}${bad}`)).status, 400, bad);
    const r = await fetch(`http://127.0.0.1:${port}/`);
    assert.equal(r.status, 200);
    assert.equal(await r.text(), "<p>ok</p>");
  } finally {
    server.kill();
  }
});
