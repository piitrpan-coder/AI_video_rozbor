#!/usr/bin/env bash
set -euo pipefail

export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"

cd "$(dirname "$0")"

APP_ID="ai-video-rozbor"
STATUS_PATH="/api/system/status"
HOST="${FILM_PREP_HOST:-127.0.0.1}"

if [ -n "${FILM_PREP_PORT:-}" ]; then
  PORT="$FILM_PREP_PORT"
elif command -v local-port >/dev/null 2>&1; then
  PORT="$(local-port get "$APP_ID" --host "$HOST" --check-path "$STATUS_PATH" --check-app "$APP_ID")"
else
  PORT="$(python3 - "$HOST" <<'PY'
import socket, sys
host = sys.argv[1]
for port in range(18000, 19000):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
            print(port)
            sys.exit(0)
        except OSError:
            pass
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
    s.bind((host, 0))
    print(s.getsockname()[1])
PY
)"
fi

echo "Spouštím Filmovou střižnu pro AI na http://${HOST}:${PORT}"
echo "Server běží striktně lokálně. Pro ukončení stiskni Ctrl+C."

exec uv run uvicorn app.main:app --host "$HOST" --port "$PORT"
