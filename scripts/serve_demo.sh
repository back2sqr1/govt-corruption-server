#!/usr/bin/env bash
#
# Launch the Govt Corruption Server and expose it publicly via a Cloudflare quick
# tunnel — intended for a short-lived demo. The tunnel URL changes each run and the
# whole thing stops when you Ctrl-C (or your laptop sleeps).
#
# Usage:
#   ./scripts/serve_demo.sh            # serve data/real on port 8000
#   PORT=9000 DATA=./data ./scripts/serve_demo.sh
#
# Requirements: .venv set up (pip install -r requirements.txt) and `cloudflared`
# (brew install cloudflared).

set -euo pipefail
cd "$(dirname "$0")/.."

PORT="${PORT:-8000}"
DATA="${DATA:-$(pwd)/data/real}"
VENV="$(pwd)/.venv"

command -v cloudflared >/dev/null || { echo "cloudflared not found (brew install cloudflared)"; exit 1; }
[ -x "$VENV/bin/uvicorn" ] || { echo "venv missing; run: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"; exit 1; }

echo "Serving $DATA on http://127.0.0.1:$PORT"
GOVT_DATA_DIR="$DATA" "$VENV/bin/uvicorn" app.main:app --host 127.0.0.1 --port "$PORT" --log-level warning &
UVICORN_PID=$!

# Stop both processes on exit.
cleanup() { echo; echo "Shutting down..."; kill "$UVICORN_PID" "${CF_PID:-}" 2>/dev/null || true; }
trap cleanup EXIT INT TERM

# Wait for the API to answer before tunneling.
for _ in $(seq 1 30); do
  curl -sf "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1 && break
  sleep 0.5
done

echo "Opening Cloudflare tunnel (public HTTPS URL below; share the /docs link)..."
cloudflared tunnel --url "http://127.0.0.1:$PORT" &
CF_PID=$!

wait "$CF_PID"
