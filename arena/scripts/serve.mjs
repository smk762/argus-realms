// Local dev server for arena/dist: static files with the headers from dist/_headers (so the CSP is exercised as on
// Cloudflare Pages). Like Pages on *.pages.dev, it ignores Range headers and always answers 200 with the whole file,
// so nothing that depends on range requests can pass here and fail live. Loopback only.   node scripts/serve.mjs dist [port]
import { createServer } from "node:http";
import { readFile, stat } from "node:fs/promises";
import { extname, join, normalize, resolve, sep } from "node:path";

const root = resolve(process.argv[2] || "dist");
const port = Number(process.argv[3] || 8120);
const TYPES = {
  ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
  ".json": "application/json", ".wasm": "application/wasm", ".zip": "application/zip", ".whl": "application/zip",
  ".png": "image/png", ".webp": "image/webp", ".svg": "image/svg+xml", ".ico": "image/x-icon", ".geojson": "application/geo+json",
};

// _headers: a path pattern line, then indented "Name: value" lines. "*" matches anything.
function parseHeaders(text) {
  const rules = [];
  for (const [n, line] of text.split("\n").entries()) {
    if (!line.trim()) continue;
    if (!/^\s/.test(line)) { rules.push({ re: new RegExp(`^${line.trim().replace(/[.+?^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*")}$`), h: [] }); continue; }
    const i = line.indexOf(":");
    if (!rules.length || i < 0) throw new Error(`_headers line ${n + 1}: ${!rules.length ? "a header before any path" : "not Name: value"}: ${line.trim()}`);
    rules.at(-1).h.push([line.slice(0, i).trim(), line.slice(i + 1).trim()]);
  }
  return rules;
}

const rules = parseHeaders(await readFile(join(root, "_headers"), "utf8").catch(() => ""));

createServer(async (req, res) => {
  const url = new URL(req.url, "http://localhost");
  if (process.env.SERVE_LOG) console.log(req.method, url.pathname, req.headers.range || "");
  let path;
  try { path = normalize(decodeURIComponent(url.pathname)); } catch { res.writeHead(400).end(); return; } // a bad %-escape
  let file = join(root, path);
  // A ".." segment can't climb out of an absolute path after normalize; check the result, not the name ("a..b.png").
  if (file !== root && !file.startsWith(root + sep)) { res.writeHead(400).end(); return; }
  try { if ((await stat(file)).isDirectory()) file = join(file, "index.html"); } catch { /* 404 below */ }
  try {
    const body = await readFile(file);
    // Every matching rule counts, and a header two of them set is joined with a comma, as on Pages (two CSPs both apply).
    const set = new Map();
    for (const r of rules) if (r.re.test(url.pathname)) for (const [k, v] of r.h) {
      const name = k.toLowerCase();
      set.set(name, set.has(name) ? `${set.get(name)}, ${v}` : v);
    }
    const type = TYPES[extname(file)] || "application/octet-stream";
    res.writeHead(200, { "content-type": type, ...Object.fromEntries(set) }).end(body);
  } catch {
    // Like Pages: a 404.html at the root is the body of every 404 (and without one, Pages would answer 200 with the
    // home page, so a page that leans on that fallback can't pass here).
    const page = await readFile(join(root, "404.html")).catch(() => null);
    if (page) res.writeHead(404, { "Content-Type": TYPES[".html"] }).end(page);
    else res.writeHead(404, { "Content-Type": "text/plain" }).end("not found");
  }
}).listen(port, "127.0.0.1", () => console.log(`arena: http://127.0.0.1:${port}/`));
