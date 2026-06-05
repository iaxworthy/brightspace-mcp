# brightspace-mcp

A Python MCP server for D2L Brightspace that works with **any school and any SSO provider** — including CAS, SAML, Shibboleth, and Duo — that the popular npm `brightspace-mcp-server` cannot handle.

Connect it to Cursor, Claude Desktop, or any MCP-compatible assistant and ask:

- *"What assignments are due this week?"*
- *"Export assignment instructions for my PM course."*
- *"Download all readings from MOR-530."*

**Tested on:** USC (`https://brightspace.usc.edu`, CAS + Duo). Defaults to USC; set `BRIGHTSPACE_URL` for other schools.

## Tools

| Tool | What it does |
|------|-------------|
| `get_courses` | Enrolled courses with names, codes, IDs |
| `get_assignments` | Upcoming (or all) assignments |
| `get_grades` | Grade values per course |
| `get_announcements` | Instructor announcements |
| `get_upcoming_events` | Brightspace calendar events |
| `list_course_content` | Full Content tree (modules, files, links) |
| `download_course_files` | Download file-type topics to a local folder |
| `export_assignment_briefs` | Dropbox assignment instructions → `assignments/_briefs/*.md` |
| `sync_course_folder` | Files + HTML→markdown readings + assignment briefs (one shot) |
| `build_offline_study_folder` | All enrollments mirrored locally + manifest |

## Quick setup

```bash
git clone https://github.com/iaxworthy/brightspace-mcp.git
cd brightspace-mcp
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium
```

### Authenticate

```bash
cd brightspace-mcp
source .venv/bin/activate
python auth.py
```

Log in in the browser (USC: `you@usc.edu` + Duo). Wait for courses to load. Terminal prints `✓ Authentication successful!`

**Timeout but already logged in?** `python auth.py --manual`

### Cursor MCP (`~/.cursor/mcp.json`)

```json
"brightspace-usc": {
  "command": "/absolute/path/to/brightspace-mcp/.venv/bin/python",
  "args": ["/absolute/path/to/brightspace-mcp/server.py"],
  "env": {
    "BRIGHTSPACE_URL": "https://brightspace.usc.edu"
  }
}
```

Restart Cursor after saving.

## Re-auth (session expired)

Sessions last a few days. When tools return **403**:

```bash
cd brightspace-mcp
source .venv/bin/activate
python auth.py
```

Then **Cmd+Q Cursor** and reopen.

**Full runbook:** [TROUBLESHOOTING.md](./TROUBLESHOOTING.md) — symptom table, `check-session.sh`, stale-cookie nuke, extractor bootstrap.

Helper scripts (run from repo root **after** `source .venv/bin/activate`):

- `./reauth.sh` — wrapper around `python auth.py`
- `./check-session.sh` — quick session health check

## Optional: PDF/DOCX reading extractors

For `sync_course_folder` / HTML postprocess to extract text from PDFs and DOCX:

```bash
./scripts/bootstrap-extractors.sh
```

Installs to `~/.brightspace-mcp/extractor-deps/` (outside the venv — faster on cloud-synced drives).

## Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `BRIGHTSPACE_URL` | `https://brightspace.usc.edu` | School Brightspace base URL |

Session cookies: `~/.brightspace-mcp/usc-session.json` (USC). All traffic is direct to your school's Brightspace — no third party.

## How it works

1. `auth.py` opens Chromium; you log in manually (any SSO/MFA).
2. Cookies save to `~/.brightspace-mcp/`.
3. `server.py` calls the D2L Valence REST API with those cookies.
4. API versions resolve via `/d2l/api/versions/` (no hardcoded `1.x` placeholders).

## License

MIT
