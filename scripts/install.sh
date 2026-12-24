#!/usr/bin/env bash
# Recreate a browserkit environment on Linux/macOS from a repo checkout.
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$DIR"
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
pip install -e .
echo "==> fetching Camoufox engine (downloads ~200MB, network required)"
python -W ignore -m camoufox fetch || echo "[!] camoufox fetch failed; retry later"
python -W ignore tools/bootstrap_fpgen.py || true
python -W ignore -m browserkit doctor || true
echo "done. run scripts/bk.sh --version"