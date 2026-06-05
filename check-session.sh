#!/usr/bin/env bash
# Quick check: is ~/.brightspace-mcp/usc-session.json still valid?
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"
if [[ ! -f .venv/bin/activate ]]; then
  echo "Missing .venv — run Fix B in 00 AGENTS/MCP-TROUBLESHOOTING-CHEATSHEET.md" >&2
  exit 1
fi
# shellcheck source=/dev/null
source .venv/bin/activate
exec python -c "
import json, sys
from pathlib import Path
import httpx

p = Path.home() / '.brightspace-mcp/usc-session.json'
if not p.exists():
    print('NO SESSION FILE — cd here, source .venv/bin/activate, python auth.py')
    sys.exit(1)
cookies = {c['name']: c['value'] for c in json.loads(p.read_text())}
r = httpx.get(
    'https://brightspace.usc.edu/d2l/api/versions/',
    cookies=cookies,
    follow_redirects=False,
    timeout=20,
)
if r.status_code == 200:
    print('Brightspace session OK')
    sys.exit(0)
print(f'Session DEAD (HTTP {r.status_code}) — source .venv/bin/activate && python auth.py')
sys.exit(1)
"
