// Race a child's 'close' (it exited and its stdio is drained, so a caller reading stderr has all of it; 'exit'
// can fire first) against the "arena:" ready line and a timeout. Used by the dev-server tests so a serve.mjs that
// accepts a bad _headers file and keeps listening fails the test instead of hanging it.
export function headersExit(server, ms = 5000) {
  return new Promise((ok, fail) => {
    let settled = false;
    const finish = (fn, value) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      fn(value);
    };
    const timer = setTimeout(() => {
      server.kill();
      finish(fail, new Error("serve.mjs kept running instead of rejecting a bad _headers file"));
    }, ms);
    let out = "";
    server.on("close", (code) => finish(ok, code));
    server.stdout.on("data", (d) => {
      out += d;
      if (out.includes("arena:")) {
        server.kill();
        finish(fail, new Error("serve.mjs accepted a bad _headers file and started listening"));
      }
    });
  });
}
