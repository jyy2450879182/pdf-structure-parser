#!/usr/bin/env bash
# One-command entry point: parse the case PDF and write /app/output/result.json.
#
#   bash scripts/run.sh [CASE_JSON] [OUT_DIR]
#
# Defaults: /input/case.json and /app/output. Exit codes: 0 ok, 2 missing input,
# 5 parser error (details are written into result.json).
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CASE="${1:-/input/case.json}"
OUT="${2:-/app/output}"

PY=""
for candidate in python3 python; do
  if command -v "$candidate" >/dev/null 2>&1; then PY="$candidate"; break; fi
done

if [ -z "$PY" ]; then
  echo '{"status":{"state":"failed","reasons":["no python3 interpreter found"]}}'
  exit 2
fi

mkdir -p "$OUT"
exec "$PY" "$DIR/parse_case.py" --case "$CASE" --out "$OUT"
