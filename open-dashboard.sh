#!/usr/bin/env bash
# Launch the mcptax dashboard (detached) and open it in the browser.
# Deps are pulled on the fly by uv, so no venv to manage.
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${MCPTAX_PORT:-8799}"
URL="http://127.0.0.1:${PORT}/"

# Always run the latest code: stop any dashboard already holding the port.
PID="$(lsof -ti:"$PORT" 2>/dev/null || true)"
if [ -n "$PID" ]; then
  kill $PID 2>/dev/null || true
  sleep 1
fi

nohup uv run --with mcp --with tiktoken python3 "$DIR/dashboard.py" \
  >/tmp/mcptax.log 2>&1 &
echo "mcptax dashboard starting → ${URL}  (opens in your browser in ~3s)"
echo "  • Budget view:   ${URL}"
echo "  • Panorama view: ${URL}panorama"
echo "log: /tmp/mcptax.log"
