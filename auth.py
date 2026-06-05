#!/usr/bin/env python3
"""
USC Brightspace — one-time browser authentication for Delilah.

Opens a real browser window. Log in with your USC credentials and approve Duo.
Session cookies are saved to ~/.brightspace-mcp/usc-session.json and reused
by server.py until they expire (typically a few days).

Re-run this script any time Delilah reports her Brightspace session has expired.

Usage:
    python auth.py
    python auth.py --manual   # press Enter when you see your courses (fallback)
"""

import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlparse


BASE_URL = os.environ.get("BRIGHTSPACE_URL", "https://brightspace.usc.edu").rstrip("/")
LOGIN_HINTS = ("login", "saml", "sso", "shib", "cas", "idp", "authenticate", "duosecurity")


def _is_logged_in_url(url: str) -> bool:
    """True when we're on USC Brightspace past SSO (not only /d2l/home)."""
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    host = (parsed.netloc or "").lower()
    if host != "brightspace.usc.edu":
        return False
    path = (parsed.path or "").lower()
    if "/d2l/" not in path:
        return False
    blob = f"{path}?{parsed.query}".lower()
    return not any(hint in blob for hint in LOGIN_HINTS)


def _verify_session(cookies_list: list) -> bool:
    """Hit the Brightspace API with captured cookies."""
    try:
        import httpx
    except ImportError:
        os.system(f"{sys.executable} -m pip install httpx --break-system-packages -q")
        import httpx

    cookies = {c["name"]: c["value"] for c in cookies_list}
    with httpx.Client(
        base_url=BASE_URL,
        cookies=cookies,
        follow_redirects=False,
        timeout=20,
    ) as client:
        resp = client.get("/d2l/api/versions/")
        if resp.status_code == 200:
            return True
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = (resp.headers.get("location") or "").lower()
            if any(h in loc for h in LOGIN_HINTS):
                return False
        return False


def _ensure_playwright() -> None:
    """Install playwright package + Chromium browser if missing."""
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except ImportError:
        print("Installing playwright...")
        rc = os.system(f"{sys.executable} -m pip install playwright --break-system-packages -q")
        if rc != 0:
            print("Failed to install playwright. Try: pip install playwright")
            sys.exit(1)

    # Probe launch — fails fast with a clear message if Chromium isn't downloaded.
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            browser.close()
    except Exception as exc:
        msg = str(exc).lower()
        if "executable doesn't exist" in msg or "playwright install" in msg:
            print("Downloading Chromium for Playwright (one-time, ~150MB)...")
            rc = os.system(f"{sys.executable} -m playwright install chromium")
            if rc != 0:
                print("Browser install failed. Run manually:")
                print(f"  {sys.executable} -m playwright install chromium")
                sys.exit(1)
        else:
            raise


def _save_and_confirm(cookies_file: Path, cookies: list) -> None:
    cookies_file.write_text(json.dumps(cookies, indent=2))
    print()
    print("✓ Authentication successful!")
    print(f"  Session saved to: {cookies_file}")
    print()
    print("You can now use Delilah's Brightspace tools in Cursor.")
    print("(Restart Cursor if the MCP server was already running.)")


def main():
    manual = "--manual" in sys.argv

    _ensure_playwright()
    from playwright.sync_api import sync_playwright

    config_dir = Path.home() / ".brightspace-mcp"
    config_dir.mkdir(exist_ok=True)
    cookies_file = config_dir / "usc-session.json"

    print()
    print("USC Brightspace — Authentication")
    print("=" * 42)
    print("A browser window will open.")
    print("Log in with your USC credentials (you@usc.edu)")
    print("and approve the Duo push when prompted.")
    print()
    print("Once you see your courses (any Brightspace page), cookies save")
    print("automatically — you can close the browser after success.")
    if manual:
        print()
        print("Manual mode: press Enter in this terminal when you're logged in.")
    print()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, slow_mo=50)
        context = browser.new_context()
        page = context.new_page()

        print("Opening browser...")
        page.goto(f"{BASE_URL}/d2l/home", wait_until="domcontentloaded", timeout=60_000)

        if manual:
            input("Press Enter when Brightspace shows your courses… ")
        else:
            print("Waiting for login (up to 5 minutes)...")
            print("(Watching for any Brightspace page past SSO — not only /d2l/home)")
            print()

            deadline = time.time() + 300
            last_print = 0.0
            logged_in = False

            while time.time() < deadline:
                url = page.url
                if _is_logged_in_url(url):
                    logged_in = True
                    print(f"Detected login at: {url}")
                    break
                now = time.time()
                if now - last_print >= 15:
                    print(f"  … still waiting (current: {url[:90]}{'…' if len(url) > 90 else ''})")
                    last_print = now
                page.wait_for_timeout(500)

            if not logged_in:
                print()
                print("Timed out waiting for login.")
                print(f"Last URL: {page.url}")
                print()
                print("If you ARE logged in in the browser, run:")
                print("  python auth.py --manual")
                browser.close()
                sys.exit(1)

        page.wait_for_timeout(1500)
        cookies = context.cookies()

        if not cookies:
            print("No cookies captured — login may not have completed. Try again.")
            browser.close()
            sys.exit(1)

        if not _verify_session(cookies):
            print()
            print("Cookies captured but Brightspace API still rejects the session.")
            print(f"Current browser URL: {page.url}")
            print("Try completing Duo again, or run:  python auth.py --manual")
            browser.close()
            sys.exit(1)

        _save_and_confirm(cookies_file, cookies)
        browser.close()


if __name__ == "__main__":
    main()
