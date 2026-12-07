#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
echo "Setting up Roshi's TrueFiling MCP..."
if [ ! -d "$ROOT/.venv" ]; then
  python3 -m venv "$ROOT/.venv"
fi
PY="$ROOT/.venv/bin/python"
"$PY" -m pip install --upgrade pip
"$PY" -m pip install -e "$ROOT"
echo "Registering https://roshi.truefiling.local/ with Roshi Server Manager..."
"$PY" -m truefiling_mcp.cli heal-host || true
echo "Roshi's TrueFiling MCP installed! Checking account setup..."
"$PY" -m truefiling_mcp.cli ensure-setup || true
echo "Ready! Run: roshi-truefiling-cli doctor"
