// The local dev server (scripts/serve.mjs): a bad request gets a 400 and the server keeps serving.
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { headersExit } from "../scripts/headers-exit.mjs";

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

test("a _headers file with a header before any path fails at start with the line it can't read", async () => {
  for (const [text, why] of [["  X-Bad: 1\n/*\n  X-Ok: 2\n", "line 1: a header before any path"], ["/*\n  no colon\n", "line 2: not Name: value"]]) {
    const root = mkdtempSync(join(tmpdir(), "arena-serve-"));
    writeFileSync(join(root, "_headers"), text);
    const server = spawn(process.execPath, [serve, root, "0"], { stdio: ["ignore", "pipe", "pipe"] });
    let err = "";
    server.stderr.on("data", (d) => { err += d; });
    try {
      const code = await headersExit(server);
      assert.notEqual(code, 0);
      assert.match(err, new RegExp(`_headers ${why}`));
    } finally {
      server.kill();
    }
  }
});

test("a listening or stuck child fails the _headers wait and is killed instead of hanging", async () => {
  // Stand-ins for a regressed serve.mjs: one prints the ready line and listens, one never exits and never prints.
  // A safety kill makes a regression to an unbounded 'exit' wait fail this test instead of hanging the runner.
  for (const [script, why, ms] of [
    ["console.log('arena: http://127.0.0.1:1/'); setInterval(() => {}, 1e6)", /accepted a bad _headers file/, 8000],
    ["setInterval(() => {}, 1e6)", /kept running instead of rejecting/, 250],
  ]) {
    const child = spawn(process.execPath, ["-e", script], { stdio: ["ignore", "pipe", "ignore"] });
    const safety = setTimeout(() => child.kill(), ms + 2000);
    const started = Date.now();
    try {
      // Same shape as the _headers test: the failure path kills in finally, so a listening child cannot outlive the wait.
      await assert.rejects(async () => {
        try {
          await headersExit(child, ms);
        } finally {
          child.kill();
        }
      }, why);
      assert.ok(Date.now() - started < ms + 1500, "wait was not bounded");
      assert.ok(child.killed, "child was not killed");
    } finally {
      clearTimeout(safety);
      child.kill();
      const hard = setTimeout(() => child.kill("SIGKILL"), 500);
      await new Promise((ok) => {
        if (child.exitCode !== null || child.signalCode !== null) return ok();
        child.on("exit", ok);
      });
      clearTimeout(hard);
    }
  }
});

test("a name with \"..\" in it is served, and no request reaches outside the root", async () => {
  const outside = mkdtempSync(join(tmpdir(), "arena-serve-"));
  writeFileSync(join(outside, "secret.txt"), "secret");
  const root = join(outside, "dist");
  mkdirSync(root);
  writeFileSync(join(root, "chunk..v2.js"), "ok");
  const port = 20000 + Math.floor(Math.random() * 20000);
  const server = spawn(process.execPath, [serve, root, String(port)], { stdio: ["ignore", "pipe", "inherit"] });
  try {
    await new Promise((ok, fail) => {
      server.stdout.on("data", (d) => String(d).includes("arena:") && ok());
      server.on("exit", (code) => fail(new Error(`serve.mjs exited with ${code}`)));
    });
    const r = await fetch(`http://127.0.0.1:${port}/chunk..v2.js`);
    assert.equal(r.status, 200);
    assert.equal(await r.text(), "ok");
    for (const climb of ["/%2E%2E%2Fsecret.txt", "/..%2Fsecret.txt", "/a/..%2F..%2Fsecret.txt"]) {
      const res = await fetch(`http://127.0.0.1:${port}${climb}`);
      assert.notEqual(await res.text(), "secret", climb);
    }
  } finally {
    server.kill();
  }
});

test("a header set by two matching _headers rules is joined with a comma, as on Pages", async () => {
  const root = mkdtempSync(join(tmpdir(), "arena-serve-"));
  writeFileSync(join(root, "index.html"), "<p>ok</p>");
  writeFileSync(join(root, "_headers"), [
    "/*", "  Content-Security-Policy: default-src 'self'", "  X-One: 1",
    "/index.html", "  Content-Security-Policy: img-src 'none'", "  Content-Type: text/plain", "",
  ].join("\n"));
  const port = 20000 + Math.floor(Math.random() * 20000);
  const server = spawn(process.execPath, [serve, root, String(port)], { stdio: ["ignore", "pipe", "inherit"] });
  try {
    await new Promise((ok, fail) => {
      server.stdout.on("data", (d) => String(d).includes("arena:") && ok());
      server.on("exit", (code) => fail(new Error(`serve.mjs exited with ${code}`)));
    });
    const both = await fetch(`http://127.0.0.1:${port}/index.html`);
    assert.equal(both.headers.get("content-security-policy"), "default-src 'self', img-src 'none'");
    assert.equal(both.headers.get("x-one"), "1");
    assert.equal(both.headers.get("content-type"), "text/plain"); // a rule replaces the server's own default
    const one = await fetch(`http://127.0.0.1:${port}/`);
    assert.equal(one.headers.get("content-security-policy"), "default-src 'self'");
    assert.equal(one.headers.get("content-type"), "text/html; charset=utf-8");
  } finally {
    server.kill();
  }
});

test("a missing path is a 404 with the root's 404.html, as on Pages", async () => {
  const root = mkdtempSync(join(tmpdir(), "arena-serve-"));
  writeFileSync(join(root, "index.html"), "<p>home</p>");
  writeFileSync(join(root, "404.html"), "<p>not found</p>");
  const port = 20000 + Math.floor(Math.random() * 20000);
  const server = spawn(process.execPath, [serve, root, String(port)], { stdio: ["ignore", "pipe", "inherit"] });
  try {
    await new Promise((ok, fail) => {
      server.stdout.on("data", (d) => String(d).includes("arena:") && ok());
      server.on("exit", (code) => fail(new Error(`serve.mjs exited with ${code}`)));
    });
    for (const path of ["/zz-no-such-page-123", "/a/b/c.png"]) {
      const r = await fetch(`http://127.0.0.1:${port}${path}`);
      assert.equal(r.status, 404, path);
      assert.equal(await r.text(), "<p>not found</p>", path);
    }
  } finally {
    server.kill();
  }
});
