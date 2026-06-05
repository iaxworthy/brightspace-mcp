# Brightspace MCP — troubleshooting cheat sheet

**Scope:** This package (`brightspace-mcp/`) + Cursor / Claude Desktop MCP config.  
**After most fixes:** quit your AI client fully (Cmd+Q) and reopen.

---

## Bookmark commands (copy-paste)

**Re-auth when session is dead (browser + Duo opens):**

```bash
cd /path/to/brightspace-mcp
source .venv/bin/activate
python auth.py
```

**If auto-detect times out but you're already logged in:**

```bash
python auth.py --manual
```

**Check session without opening your AI client:**

```bash
cd /path/to/brightspace-mcp
source .venv/bin/activate
./check-session.sh
```

Expect `Brightspace session OK`. If `Session DEAD (HTTP 403)` → re-auth above, then restart your AI client.

---

## Symptom → fix

| What you see | Fix |
|--------------|-----|
| `403 Forbidden` on assignments / courses | Re-auth (above) → restart AI client |
| `brightspace-usc` red in MCP panel | Recreate venv (Fix B) → re-auth |
| `auth.py` times out but browser shows courses | `python auth.py --manual` |
| Cookies saved but API still rejects | Complete MFA again; nuke stale session file (below) |
| PDF/DOCX readings won't convert to `.md` | Run `scripts/bootstrap-extractors.sh` once |
| MCP changes to `server.py` not picked up | Cmd+Q AI client (MCP process is long-lived) |

---

## Fix B — venv / Playwright missing

```bash
cd /path/to/brightspace-mcp
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
```

Confirm your MCP config uses **`.venv/bin/python`**, not system Python.

---

## Nuke stale cookies (re-auth loops)

```bash
mv ~/.brightspace-mcp/usc-session.json ~/.brightspace-mcp/usc-session.json.bak
# then re-auth
```

---

## Optional shell shortcuts (`~/.zshrc`)

```bash
export BS="/path/to/brightspace-mcp"
bs-auth() { cd "$BS" && source .venv/bin/activate && python auth.py "$@"; }
bs-check() { cd "$BS" && source .venv/bin/activate && ./check-session.sh; }
```

**Note:** `./reauth.sh` is a thin wrapper around `python auth.py` — run it **from inside** `brightspace-mcp` after activating the venv. Invoking it by full path from cloud-synced folders (OneDrive, iCloud) can fail; `cd` first.

---

## Session file location

| Item | Path |
|------|------|
| Saved cookies (USC) | `~/.brightspace-mcp/usc-session.json` |
| Reading extractors | `~/.brightspace-mcp/extractor-deps/` |
| Auth script | `auth.py` |
| MCP server | `server.py` |

---

## Maintenance log

| Date | Note |
|------|------|
| 2026-06-04 | Lead with `cd` + venv + `python auth.py`; added `reauth.sh`, `check-session.sh`, assignment-brief tools |
