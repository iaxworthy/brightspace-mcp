#!/usr/bin/env python3
"""
Brightspace browser authentication.

Opens a real browser window so you can complete your school's SSO login
(including any MFA step like Duo) manually. Once you land on the Brightspace
home page, session cookies are saved automatically.

Re-run this script any time the MCP server reports your session has expired.

Usage
-----
  python auth.py

  # Override school URL (or set once in your shell profile):
  BRIGHTSPACE_URL=https://yourschool.brightspace.com python auth.py

Session is saved to:
  ~/.brightspace-mcp/<school-slug>-session.json
"""

import json
import os
import sys
from pathlib import Path

# ── Python version guard ──────────────────────────────────────────────────────
if sys.version_info < (3, 10):
    print(f"ERROR: Python 3.10+ required (you have {sys.version.split()[0]}).")
    print("Install a newer Python: https://www.python.org/downloads/")
    sys.exit(1)

# ── School URL ────────────────────────────────────────────────────────────────
_ENV_URL = os.environ.get("BRIGHTSPACE_URL", "").strip().rstrip("/")

def _prompt_for_url() -> str:
    print()
    print("What is your school's Brightspace URL?")
    print("  Example: https://yourschool.brightspace.com")
    print("  (Tip: set BRIGHTSPACE_URL env var to skip this prompt in future)")
    print()
    url = input("Brightspace URL: ").strip().rstrip("/")
    if not url.startswith("http"):
        url = "https://" + url
    return url

BRIGHTSPACE_URL = _ENV_URL if _ENV_URL else _prompt_for_url()
SCHOOL_SLUG     = BRIGHTSPACE_URL.replace("https://", "").replace("http://", "").replace("/", "_")
COOKIES_FILE    = Path.home() / ".brightspace-mcp" / f"{SCHOOL_SLUG}-session.json"


def main() -> None:
    # Ensure playwright is available
    try:
        from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
    except ImportError:
        print("Installing playwright...")
        os.system(f"{sys.executable} -m pip install playwright -q")
        os.system(f"{sys.executable} -m playwright install chromium --quiet")
        from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

    COOKIES_FILE.parent.mkdir(parents=True, exist_ok=True)

    print()
    print("Brightspace — Browser Authentication")
    print("=" * 42)
    print(f"School: {BRIGHTSPACE_URL}")
    print()
    print("A browser window will open.")
    print("Complete your school's login (username, password, MFA, etc.).")
    print("Cookies are saved automatically once you reach the Brightspace home page.")
    print()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, slow_mo=100)
        context = browser.new_context()
        page    = context.new_page()

        print("Opening browser...")
        page.goto(f"{BRIGHTSPACE_URL}/d2l/home")

        print("Waiting for login to complete (up to 3 minutes)...\n")

        try:
            page.wait_for_url("**/d2l/home*", wait_until="networkidle", timeout=180_000)
        except PWTimeout:
            print("Timed out — login did not complete within 3 minutes. Please try again.")
            browser.close()
            sys.exit(1)
        except Exception as e:
            print(f"Error during login: {e}")
            browser.close()
            sys.exit(1)

        # Let the page fully settle so all auth cookies are written
        page.wait_for_timeout(2000)
        cookies = context.cookies()

        if not cookies:
            print("No cookies were captured — login may not have completed. Please try again.")
            browser.close()
            sys.exit(1)

        COOKIES_FILE.write_text(json.dumps(cookies, indent=2))
        browser.close()

    print(f"✓ Authentication successful!")
    print(f"  Session saved to: {COOKIES_FILE}")
    print()
    print("Restart your MCP client (Cursor, Claude Desktop, etc.) to connect.")


if __name__ == "__main__":
    main()
