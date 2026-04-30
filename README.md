# brightspace-mcp

A Python MCP server for D2L Brightspace that works with **any school and any SSO provider** — including CAS, SAML, Shibboleth, and others that the popular npm `brightspace-mcp-server` cannot handle.

Connect it to Claude, Cursor, or any MCP-compatible AI assistant and ask questions like:
- *"What assignments are due this week?"*
- *"Did any of my professors post an announcement today?"*
- *"Download all the slides from my course."*

## Why this exists

The widely-used npm package [`brightspace-mcp-server`](https://github.com/RohanMuppa/brightspace-mcp-server) is hardcoded for Purdue's SSO login flow. Students at other schools — USC, most CAS-based institutions, and many others — hit an authentication error and cannot connect.

This package solves that with a simple approach: **you log in once in a real browser window**, and session cookies are saved for subsequent API calls. No school-specific code or SSO automation needed.

## Tools

| Tool | What it does |
|------|-------------|
| `get_courses` | List enrolled courses with names, codes, and IDs |
| `get_assignments` | Upcoming (or all) assignments across courses |
| `get_grades` | Grade values per course |
| `get_announcements` | Instructor announcements, newest first |
| `get_upcoming_events` | Brightspace calendar events |
| `list_course_content` | Walk the full Content tree (modules, files, links) |
| `download_course_files` | Download all files for one course into a local folder |
| `build_offline_study_folder` | Mirror all enrolled courses locally with a manifest |

---

## Setup

### Prerequisites

- **Python 3.10 or newer**

  Check your version:
  ```bash
  python3 --version
  ```
  If it's below 3.10, download a newer version from [python.org](https://www.python.org/downloads/) or install via your package manager.

- A D2L Brightspace account at your school

---

### Step 1 — Get the code

```bash
git clone https://github.com/your-username/brightspace-mcp.git
cd brightspace-mcp
```

Or [download the ZIP](https://github.com/your-username/brightspace-mcp/archive/refs/heads/main.zip) and unzip it.

---

### Step 2 — Create a virtual environment and install dependencies

**macOS / Linux:**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
```

**Windows (Command Prompt):**
```cmd
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium
```

**Windows (PowerShell):**
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m playwright install chromium
```

> If `python` isn't found, try `python3` or `py` depending on your system.

---

### Step 3 — Authenticate (one-time)

```bash
python auth.py
```

The script will prompt you for your school's Brightspace URL if you haven't set it:

```
What is your school's Brightspace URL?
  Example: https://yourschool.brightspace.com

Brightspace URL: https://brightspace.yourschool.edu
```

A browser window opens. Log in with your school credentials and complete any MFA step (Duo, Microsoft Authenticator, etc.). Once you land on the Brightspace home page, cookies are saved automatically and you can close the window.

**Find your Brightspace URL:** Open Brightspace in your regular browser and copy the base URL, e.g. `https://brightspace.usc.edu` or `https://yourschool.brightspace.com`.

**Tip:** Set `BRIGHTSPACE_URL` as an environment variable to skip the prompt in future sessions:
- macOS/Linux: add `export BRIGHTSPACE_URL=https://yourschool.brightspace.com` to your `~/.zshrc` or `~/.bashrc`
- Windows: set it in System Properties → Environment Variables

---

### Step 4 — Connect to your AI client

You need the absolute path to your venv's Python. Get it by running (with the venv active):

**macOS / Linux:**
```bash
which python
# prints something like: /Users/yourname/brightspace-mcp/.venv/bin/python
```

**Windows:**
```cmd
where python
# prints something like: C:\Users\yourname\brightspace-mcp\.venv\Scripts\python.exe
```

Then add the following to your AI client's MCP config:

#### Cursor (`~/.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "brightspace": {
      "command": "/absolute/path/to/.venv/bin/python",
      "args": ["/absolute/path/to/brightspace-mcp/server.py"],
      "env": {
        "BRIGHTSPACE_URL": "https://yourschool.brightspace.com"
      }
    }
  }
}
```

#### Claude Desktop

Config file location:
- **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`
- **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`

```json
{
  "mcpServers": {
    "brightspace": {
      "command": "/absolute/path/to/.venv/bin/python",
      "args": ["/absolute/path/to/brightspace-mcp/server.py"],
      "env": {
        "BRIGHTSPACE_URL": "https://yourschool.brightspace.com"
      }
    }
  }
}
```

#### Any other MCP client

Use the same JSON structure above. The `command` is the venv Python binary; `args` is the path to `server.py`; `BRIGHTSPACE_URL` is passed as an environment variable.

**Restart your AI client after saving the config.**

---

## Usage

Once connected, ask your AI assistant natural language questions:

```
What courses am I enrolled in?
What assignments are due in the next two weeks?
Am I passing everything this semester?
Did any professor post an announcement this week?
List all the content files in my Economics course.
Download all files from my marketing course to ~/Desktop/marketing-files
Build me an offline study folder at ~/brightspace-offline
```

---

## Re-authenticating

Session cookies typically expire after a few days. When your AI reports a Brightspace session error, re-run auth:

**macOS / Linux:**
```bash
cd /path/to/brightspace-mcp
source .venv/bin/activate
python auth.py
```

**Windows:**
```cmd
cd C:\path\to\brightspace-mcp
.venv\Scripts\activate
python auth.py
```

Then restart your AI client.

---

## Configuration

| Environment variable | Default | Description |
|---------------------|---------|-------------|
| `BRIGHTSPACE_URL` | *(prompted)* | Your school's Brightspace base URL |

Session cookies are stored at `~/.brightspace-mcp/<school>-session.json`. Nothing is sent to any third party — all traffic goes directly between your machine and your school's Brightspace server.

---

## Adding to an existing agent

If you're building a personal agent (e.g. in Cursor or Claude) and want to give it Brightspace awareness, add the MCP entry above to your agent's MCP config. The tools are self-describing and work well with system prompts like:

> *"You have access to a `brightspace-usc` MCP tool. Use it to answer questions about courses, assignments, grades, and announcements from Brightspace."*

---

## How it works

1. `auth.py` opens a Chromium browser and navigates to your Brightspace home page
2. You complete login manually — any SSO provider, any MFA method works
3. Cookies are extracted and saved locally (`~/.brightspace-mcp/`)
4. `server.py` loads those cookies on every request and calls the D2L Valence REST API directly
5. API versions are resolved dynamically via `/d2l/api/versions/` — no hardcoded version numbers

---

## Troubleshooting

**Browser doesn't open**
Make sure Chromium installed correctly: `python -m playwright install chromium`

**"No session found" error from the MCP server**
Run `python auth.py` to create or refresh your session.

**Login completes but cookies aren't captured**
Some schools redirect through multiple pages after Duo. If you see the Brightspace homepage but the script reports no cookies, try logging in more slowly and waiting a few seconds before closing the window.

**`mcp` package not found / Python version error**
Ensure you're running Python 3.10+ and that your venv is active before installing. Run `python --version` inside the venv to confirm.

**Windows: `Activate.ps1` is blocked by execution policy**
Run `Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser` in PowerShell, then try again.

**MCP server not showing up in Cursor / Claude Desktop**
- Check that the `command` path in your config points to the venv Python, not the system Python
- Make sure there are no typos in the path (use forward slashes even on Windows in JSON)
- Restart the AI client fully after editing the config

---

## Supported schools

Tested on **USC** (CAS + Duo SSO). Should work with any D2L Brightspace instance — SSO provider doesn't matter since auth is manual.

If you've tested on another school, open a PR to add it here.

## Contributing

PRs welcome — new tools, automated SSO flows for specific schools, Windows testing, bug fixes.

## License

MIT
