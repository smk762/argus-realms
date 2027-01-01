#!/usr/bin/env bash
# Bombadil property tests for the solo arena (#89): serve arena/dist and let Bombadil drive a browser around it.
#
#   make arena-bombadil                             # builds the arena, then 3 minutes
#   TIME_LIMIT=20m CHROME=/path/to/chrome arena/bombadil/run.sh      # an arena/dist already built
#
# Needs `npm ci` in arena/, a build in arena/dist, and Chrome or Chromium (CHROME, else the one on PATH). The trace lands
# in arena/bombadil/out: step through it with `npx bombadil browser inspect bombadil/out` in arena/.
#
# Not argus-ci's reusable bombadil.yml, which can pass neither of two options this page needs:
# - no JavaScript instrumentation: the instrumented code uses `window`, which the game's web worker doesn't have;
# - software WebGL: without it the map never loads, and neither does the game.
set -euo pipefail

cd "$(dirname "$0")/.."
bombadil=node_modules/.bin/bombadil
[[ -x "$bombadil" ]] || { echo "run npm ci in arena/ first" >&2; exit 2; }
[[ -f dist/index.html ]] || { echo "no arena/dist: run make arena-bombadil" >&2; exit 2; }
chrome="${CHROME:-$(command -v chromium || command -v google-chrome || true)}"
[[ -x "$chrome" ]] || { echo "no Chrome found: set CHROME=/path/to/chrome" >&2; exit 2; }

tmp="$(mktemp -d)"
server=""
cleanup() { [[ -z "$server" ]] || kill "$server" 2>/dev/null || true; rm -rf "$tmp"; }
trap cleanup EXIT

# Bombadil starts the browser named in CHROME, and has no option for extra browser flags.
printf '#!/bin/sh\nexec "%s" "$@" --use-angle=swiftshader --enable-unsafe-swiftshader --disable-dev-shm-usage\n' "$chrome" >"$tmp/chromium"
chmod +x "$tmp/chromium"

port="${PORT:-4173}"
url="http://127.0.0.1:$port/"
node scripts/serve.mjs dist "$port" >"$tmp/server.log" 2>&1 &
server=$!
ready=0
for _ in $(seq 1 50); do
  if curl -sf -o /dev/null "$url"; then ready=1; break; fi
  sleep 0.1
done
if [[ "$ready" -ne 1 ]] || ! kill -0 "$server" 2>/dev/null; then
  cat "$tmp/server.log" >&2
  exit 2
fi

CHROME="$tmp/chromium" "$bombadil" browser test --headless --no-sandbox --instrument-javascript "" --exit-on-violation \
  --time-limit "${TIME_LIMIT:-3m}" --output-path bombadil/out --output-path-overwrite "$url" bombadil/spec.ts
