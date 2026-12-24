#!/usr/bin/env bash
# Launcher that works from a repo checkout (uses .venv if present) or from PATH.
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PYTHONUTF8=1
export PYTHONWARNINGS=ignore
if [ -x "$DIR/.venv/bin/python" ]; then
  exec "$DIR/.venv/bin/python" -W ignore -m browserkit "$@"
fi
exec python3 -W ignore -m browserkit "$@"