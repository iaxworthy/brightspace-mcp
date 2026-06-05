#!/usr/bin/env bash
# USC Brightspace — re-login (saves cookies for the MCP server).
# Run FROM this directory (cd here first — don't invoke by OneDrive full path):
#   cd /path/to/brightspace-mcp
#   source .venv/bin/activate && ./reauth.sh
# Or skip the wrapper: source .venv/bin/activate && python auth.py [--manual]
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"
if [[ ! -f .venv/bin/activate ]]; then
  echo "Missing .venv — run Fix B in 00 AGENTS/MCP-TROUBLESHOOTING-CHEATSHEET.md" >&2
  exit 1
fi
# shellcheck source=/dev/null
source .venv/bin/activate
exec python auth.py "$@"
