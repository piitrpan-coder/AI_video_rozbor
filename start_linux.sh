#!/usr/bin/env bash
set -euo pipefail

export PATH="$HOME/.local/bin:$PATH"

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR"

APP_ID="ai-video-rozbor"
STATUS_PATH="/api/system/status"
HOST="${FILM_PREP_HOST:-127.0.0.1}"

resolve_port() {
  if [ -n "${FILM_PREP_PORT:-}" ]; then
    echo "$FILM_PREP_PORT"
    return
  fi
  if command -v local-port >/dev/null 2>&1; then
    local-port get "$APP_ID" --host "$HOST" --check-path "$STATUS_PATH" --check-app "$APP_ID"
    return
  fi
  python3 - "$HOST" "$STATUS_PATH" "$APP_ID" <<'PY'
import json, socket, sys, urllib.request
host, path, app_id = sys.argv[1], sys.argv[2], sys.argv[3]
for port in range(18000, 19000):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((host, port))
        print(port)
        sys.exit(0)
    except OSError:
        try:
            with urllib.request.urlopen(f"http://{host}:{port}{path}", timeout=0.4) as r:
                if json.loads(r.read().decode("utf-8")).get("app") == app_id:
                    print(port)
                    sys.exit(0)
        except Exception:
            pass
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
    s.bind((host, 0))
    print(s.getsockname()[1])
PY
}

is_running() {
  python3 - "$HOST" "$PORT" "$STATUS_PATH" "$APP_ID" <<'PY'
import json, sys, urllib.request
host, port, path, app_id = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
try:
    with urllib.request.urlopen(f"http://{host}:{port}{path}", timeout=0.5) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        sys.exit(0 if data.get("app") == app_id else 1)
except Exception:
    sys.exit(1)
PY
}

is_port_busy() {
  python3 - "$HOST" "$PORT" <<'PY'
import socket, sys
host, port = sys.argv[1], int(sys.argv[2])
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
    try:
        s.bind((host, port))
        sys.exit(1)
    except OSError:
        sys.exit(0)
PY
}

PORT="$(resolve_port)"
URL="http://${HOST}:${PORT}"
LOG_FILE="${TMPDIR:-/tmp}/${APP_ID}.log"

if ! is_running; then
  if is_port_busy; then
    echo "Chyba: Port ${HOST}:${PORT} je obsazený jinou aplikací. Ukonči ji nebo zruš FILM_PREP_PORT."
    exit 1
  fi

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
  echo "Otevírám ${URL}"
  if command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$URL" >/dev/null 2>&1 &
  fi
else
  echo "Server se nepodařilo spustit. Zkontroluj log: $LOG_FILE"
  exit 1
fi
