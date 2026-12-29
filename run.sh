#!/usr/bin/env bash
# Convenience launcher for the Levenshtein Automata Spell Checker web app.
# Usage:
#   ./run.sh                 # starts web server on http://localhost:8000
#   ./run.sh --port 8080     # custom port (all flags forwarded to app.py)
set -euo pipefail

cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"

if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "Error: python3 is required (Python 3.10+). No third-party packages are needed." >&2
  exit 1
fi

if [ ! -s data/english_words.txt ] || [ ! -s data/english_freq.tsv ]; then
  echo "Dictionary data not found in data/. Running scripts/prepare_data.py ..."
  "$PYTHON" scripts/prepare_data.py
fi

exec "$PYTHON" app.py "$@"
