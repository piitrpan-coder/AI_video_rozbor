#!/usr/bin/env bash
set -euo pipefail

export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR"

HOST="${FILM_PREP_HOST:-127.0.0.1}"
PORT="${FILM_PREP_PORT:-8765}"
URL="http://${HOST}:${PORT}"
LOG_FILE="${TMPDIR:-/tmp}/ai-video-rozbor.log"

is_running() {
  python3 - "$HOST" "$PORT" <<'PY'
import socket, sys
host, port = sys.argv[1], int(sys.argv[2])
try:
    with socket.create_connection((host, port), timeout=0.5):
        sys.exit(0)
except OSError:
    sys.exit(1)
PY
}

if ! is_running; then
  if [ -x "$APP_DIR/.venv/bin/uvicorn" ]; then
    nohup "$APP_DIR/.venv/bin/uvicorn" app.main:app --host "$HOST" --port "$PORT" >"$LOG_FILE" 2>&1 </dev/null &
  else
    nohup uv run uvicorn app.main:app --host "$HOST" --port "$PORT" >"$LOG_FILE" 2>&1 </dev/null &
  fi

  for _ in $(seq 1 30); do
    if is_running; then
      break
    fi
    sleep 0.25
  done
fi

if is_running; then
  open "$URL"
else
  echo "Server se nepodařilo spustit. Zkontroluj log: $LOG_FILE"
  exit 1
fi
