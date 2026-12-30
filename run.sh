#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

HOST="${FILM_PREP_HOST:-127.0.0.1}"
PORT="${FILM_PREP_PORT:-8765}"

echo "Spouštím Filmovou střižnu pro AI na http://${HOST}:${PORT}"
echo "Server běží striktně lokálně. Pro ukončení stiskni Ctrl+C."

exec uv run uvicorn app.main:app --host "$HOST" --port "$PORT"
