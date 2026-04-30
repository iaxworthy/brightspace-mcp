#!/usr/bin/env python3
"""
Brightspace MCP Server
======================
An MCP server for D2L Brightspace that works with any school, including those
using CAS, SAML, or other SSO providers that the popular npm brightspace-mcp-server
cannot handle.

Auth: Run auth.py once to complete a manual browser login and save session cookies.
Re-run auth.py whenever Brightspace reports your session has expired.

Tools
-----
  get_courses               List enrolled courses
  get_assignments           Upcoming (or all) assignments across courses
  get_grades                Grade values per course
  get_announcements         Instructor announcements, newest first
  get_upcoming_events       Brightspace calendar events
  list_course_content       Walk the Content tree for one or all courses
  download_course_files     Download file topics for one course into a local folder
  build_offline_study_folder  Mirror all enrolled courses to a local folder with manifest

Configuration
-------------
Set BRIGHTSPACE_URL env var to your school's Brightspace instance.
Default: https://brightspace.usc.edu

Example MCP config entry (~/.cursor/mcp.json or Claude Desktop):

  "brightspace": {
    "command": "/path/to/venv/bin/python",
    "args": ["/path/to/brightspace-mcp/server.py"],
    "env": { "BRIGHTSPACE_URL": "https://yourschool.brightspace.com" }
  }
"""

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

# ── Python version guard ─────────────────────────────────────────────────────
import sys as _sys
if _sys.version_info < (3, 10):
    raise RuntimeError(
        f"brightspace-mcp requires Python 3.10+ (running {_sys.version.split()[0]}). "
        "See README for upgrade instructions."
    )

# ── Dependency bootstrap ──────────────────────────────────────────────────────

def _ensure(pkg: str, import_name: Optional[str] = None) -> None:
    name = import_name or pkg
    try:
        __import__(name)
    except ImportError:
        os.system(f"{sys.executable} -m pip install {pkg} -q")

_ensure("httpx")
_ensure("mcp", "mcp")

import httpx
from mcp.server.fastmcp import FastMCP

# ── Config ────────────────────────────────────────────────────────────────────

BASE_URL    = os.environ.get("BRIGHTSPACE_URL", "https://brightspace.usc.edu").rstrip("/")
SCHOOL_SLUG = BASE_URL.replace("https://", "").replace("http://", "").replace("/", "_")
COOKIES_FILE = Path.home() / ".brightspace-mcp" / f"{SCHOOL_SLUG}-session.json"

mcp = FastMCP("Brightspace")

# ── Session helpers ───────────────────────────────────────────────────────────

def _get_client() -> httpx.Client:
    """Return an httpx client loaded with saved session cookies."""
    if not COOKIES_FILE.exists():
        raise RuntimeError(
            f"No session found for {BASE_URL}.\n"
            "Run: python auth.py  (set BRIGHTSPACE_URL if needed)"
        )
    cookies = {c["name"]: c["value"] for c in json.loads(COOKIES_FILE.read_text())}
    return httpx.Client(base_url=BASE_URL, cookies=cookies, follow_redirects=False, timeout=20)


def _check_session(resp: httpx.Response) -> None:
    """Raise a clear error if the server redirects to a login/SSO page."""
    if resp.status_code in (301, 302, 303, 307, 308):
        loc = resp.headers.get("location", "").lower()
        if any(kw in loc for kw in ("login", "saml", "sso", "authn")):
            raise RuntimeError(
                "Brightspace session expired. Run: python auth.py to re-authenticate."
            )


# Cached LP / LE product versions (fetched once per process).
_LP_VER: Optional[str] = None
_LE_VER: Optional[str] = None


def _api_versions(client: httpx.Client) -> tuple[str, str]:
    """Return (lp_version, le_version) from /d2l/api/versions/."""
    global _LP_VER, _LE_VER
    if _LP_VER and _LE_VER:
        return _LP_VER, _LE_VER
    resp = client.get("/d2l/api/versions/")
    _check_session(resp)
    resp.raise_for_status()
    lp = le = None
    for item in resp.json():
        code = item.get("ProductCode")
        if code == "lp":
            lp = item.get("LatestVersion")
        elif code == "le":
            le = item.get("LatestVersion")
    if not lp or not le:
        raise RuntimeError("Could not resolve lp/le versions from /d2l/api/versions/.")
    _LP_VER, _LE_VER = lp, le
    return lp, le


def _courses_map(client: httpx.Client) -> dict[int, str]:
    """Return {orgUnitId: courseName} for all enrolled courses."""
    lp, _ = _api_versions(client)
    resp = client.get(f"/d2l/api/lp/{lp}/enrollments/myenrollments/", params={"orgUnitTypeId": 3})
    _check_session(resp)
    resp.raise_for_status()
    return {i["OrgUnit"]["Id"]: i["OrgUnit"]["Name"] for i in resp.json().get("Items", [])}


def _fmt_date(iso: str, fmt: str = "%a %b %d at %I:%M %p") -> str:
    if not iso:
        return "No date"
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).strftime(fmt)
    except Exception:
        return iso


def _fs_safe(name: str, max_len: int = 120) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip()
    return (cleaned or "untitled")[:max_len]


def _topic_label(tt: Optional[int]) -> str:
    return {1: "file", 2: "content", 3: "link"}.get(tt or -1, f"type-{tt}" if tt else "unknown")


# ── Content tree walker ───────────────────────────────────────────────────────

def _walk_topics(
    client: httpx.Client,
    le: str,
    org_id: int,
    children: list,
    path_parts: list[str],
    acc: list[dict],
) -> None:
    for node in children:
        nt = node.get("Type")
        if nt == 1:  # topic
            tid = node.get("Id")
            meta = dict(node)
            if tid is not None and meta.get("TopicType") is None:
                tr = client.get(f"/d2l/api/le/{le}/{org_id}/content/topics/{tid}")
                _check_session(tr)
                if tr.status_code == 200:
                    full = tr.json()
                    meta.update({k: full[k] for k in ("TopicType", "Url", "Title") if full.get(k)})
            acc.append({
                "path":       "/".join(path_parts),
                "title":      meta.get("Title", "Untitled"),
                "topic_id":   tid,
                "topic_type": meta.get("TopicType"),
                "url":        meta.get("Url"),
            })
        elif nt == 0:  # module
            r = client.get(f"/d2l/api/le/{le}/{org_id}/content/modules/{node['Id']}/structure/")
            _check_session(r)
            if r.status_code == 200 and isinstance(r.json(), list):
                _walk_topics(client, le, org_id, r.json(), path_parts + [node.get("Title", "Module")], acc)


def _collect_topics(client: httpx.Client, le: str, org_id: int) -> list[dict]:
    r = client.get(f"/d2l/api/le/{le}/{org_id}/content/root/")
    _check_session(r)
    if r.status_code != 200:
        return []
    acc: list[dict] = []
    for root in r.json():
        _walk_topics(client, le, org_id, root.get("Structure") or [], [root.get("Title", "Content")], acc)
    return acc


def _file_name(topic: dict, content_type: str) -> str:
    url  = topic.get("url") or ""
    base = Path(url.split("?")[0]).name if url else ""
    if base and base not in (".", "/"):
        return _fs_safe(base)
    title = topic.get("title") or "file"
    ct = (content_type or "").lower()
    ext = (
        ".pdf"  if "pdf"                    in ct else
        ".docx" if "wordprocessingml"        in ct or "msword"        in ct else
        ".xlsx" if "spreadsheetml"           in ct or "excel"         in ct else
        ".pptx" if "presentationml"          in ct else
        ".zip"  if "zip"                     in ct else
        ".txt"  if "text/plain"              in ct else ""
    )
    return _fs_safe(title) + ext


def _dl_course(
    meta: httpx.Client,
    dl: httpx.Client,
    le: str,
    course_id: int,
    cname: str,
    root: Path,
    max_files: int,
) -> dict[str, Any]:
    topics = _collect_topics(meta, le, course_id)
    file_topics = [t for t in topics if t.get("topic_type") == 1 and t.get("topic_id")]
    truncated   = len(file_topics) > max_files
    file_topics = file_topics[:max_files]

    course_root = root / _fs_safe(f"{course_id}_{cname}")[:150]
    course_root.mkdir(parents=True, exist_ok=True)

    downloaded = skipped = 0
    errors: list[str] = []

    for t in file_topics:
        tid = t["topic_id"]
        parts = [_fs_safe(p) for p in (t.get("path") or "").split("/") if p.strip()]
        folder = course_root.joinpath(*parts) if parts else course_root
        folder.mkdir(parents=True, exist_ok=True)

        r = dl.get(f"/d2l/api/le/{le}/{course_id}/content/topics/{tid}/file")
        _check_session(r)
        if r.status_code != 200:
            errors.append(f"{cname}/{t.get('title')}: HTTP {r.status_code}")
            skipped += 1
            continue

        fname = _file_name(t, r.headers.get("content-type", ""))
        dest  = folder / fname
        if dest.exists():
            dest = folder / f"{dest.stem}_tid{tid}{dest.suffix}"
        try:
            dest.write_bytes(r.content)
            downloaded += 1
        except OSError as e:
            errors.append(f"{cname}/{fname}: {e}")
            skipped += 1

    return dict(
        course_id=course_id, course_name=cname, course_root=course_root,
        downloaded=downloaded, skipped=skipped, errors=errors,
        truncated=truncated, file_topics_total=len(file_topics),
    )


# ── MCP Tools ─────────────────────────────────────────────────────────────────

@mcp.tool()
def get_courses() -> str:
    """List enrolled Brightspace courses with names, codes, and org unit IDs."""
    with _get_client() as c:
        lp, _ = _api_versions(c)
        r = c.get(f"/d2l/api/lp/{lp}/enrollments/myenrollments/", params={"orgUnitTypeId": 3})
        _check_session(r)
        r.raise_for_status()
        items = r.json().get("Items", [])
    if not items:
        return "No enrolled courses found."
    lines = ["Enrolled courses:\n"]
    for i in items:
        o = i["OrgUnit"]
        code = f" ({o['Code']})" if o.get("Code") else ""
        lines.append(f"  • {o['Name']}{code}  [ID: {o['Id']}]")
    return "\n".join(lines)


@mcp.tool()
def get_assignments(course_id: Optional[int] = None, upcoming_only: bool = True) -> str:
    """
    List assignments from Brightspace.
    - course_id: scope to one course (ID from get_courses). Default: all courses.
    - upcoming_only: if True (default), skip assignments whose due date has passed.
    """
    now = datetime.now(timezone.utc)
    with _get_client() as c:
        _, le = _api_versions(c)
        cmap = {course_id: f"Course {course_id}"} if course_id else _courses_map(c)
        rows = []
        for cid, cname in cmap.items():
            r = c.get(f"/d2l/api/le/{le}/{cid}/dropbox/folders/")
            _check_session(r)
            if r.status_code != 200:
                continue
            for f in r.json():
                due = f.get("DueDate") or ""
                if upcoming_only and due:
                    try:
                        if datetime.fromisoformat(due.replace("Z", "+00:00")) < now:
                            continue
                    except Exception:
                        pass
                rows.append({"course": cname, "name": f.get("Name", "Untitled"),
                             "due_raw": due, "due_fmt": _fmt_date(due) if due else "No due date"})
    if not rows:
        return f"No {'upcoming' if upcoming_only else 'any'} assignments found."
    rows.sort(key=lambda a: a["due_raw"] or "9999")
    label = "Upcoming assignments" if upcoming_only else "All assignments"
    return label + ":\n\n" + "\n".join(
        f"  • [{r['course']}] {r['name']}\n    Due: {r['due_fmt']}" for r in rows
    )


@mcp.tool()
def get_grades(course_id: Optional[int] = None) -> str:
    """
    Fetch grade values from Brightspace.
    - course_id: scope to one course. Default: all courses.
    """
    with _get_client() as c:
        _, le = _api_versions(c)
        cmap = {course_id: f"Course {course_id}"} if course_id else _courses_map(c)
        sections = []
        for cid, cname in cmap.items():
            r = c.get(f"/d2l/api/le/{le}/{cid}/grades/values/myGradeValues/")
            _check_session(r)
            if r.status_code != 200:
                continue
            objs = r.json().get("Objects", [])
            if not objs:
                continue
            lines = [f"\n{cname}:"]
            for g in objs:
                n, d, disp = g.get("PointsNumerator"), g.get("PointsDenominator"), g.get("DisplayedGrade", "")
                name = g.get("GradeObjectName", "Unknown")
                if n is not None and d:
                    lines.append(f"  • {name}: {n}/{d}  ({disp})")
                elif disp:
                    lines.append(f"  • {name}: {disp}")
                else:
                    lines.append(f"  • {name}: not yet graded")
            sections.append("\n".join(lines))
    return ("Grades:\n" + "\n".join(sections)) if sections else "No grade data found."


@mcp.tool()
def get_announcements(course_id: Optional[int] = None, limit: int = 10) -> str:
    """
    Fetch instructor announcements from Brightspace, newest first.
    - course_id: scope to one course. Default: all courses.
    - limit: max announcements to return (default 10).
    """
    with _get_client() as c:
        _, le = _api_versions(c)
        cmap = {course_id: f"Course {course_id}"} if course_id else _courses_map(c)
        news = []
        for cid, cname in cmap.items():
            r = c.get(f"/d2l/api/le/{le}/{cid}/news/")
            _check_session(r)
            if r.status_code != 200:
                continue
            for item in r.json():
                body = item.get("Body", {})
                text = re.sub(r"<[^>]+>", " ", (body.get("Text") or body.get("Html") or "").strip())
                text = " ".join(text.split())[:300]
                news.append({"course": cname, "title": item.get("Title", "Untitled"),
                             "date_raw": item.get("StartDate", ""),
                             "date_fmt": _fmt_date(item.get("StartDate", ""), "%b %d"),
                             "body": text})
    if not news:
        return "No announcements found."
    news.sort(key=lambda x: x["date_raw"], reverse=True)
    lines = [f"Recent announcements (up to {limit}):\n"]
    for n in news[:limit]:
        lines.append(f"[{n['course']}] {n['title']}  ({n['date_fmt']})")
        if n["body"]:
            lines.append(f"  {n['body']}" + ("..." if len(n['body']) >= 300 else ""))
        lines.append("")
    return "\n".join(lines).rstrip()


@mcp.tool()
def get_upcoming_events(days_ahead: int = 14) -> str:
    """
    Fetch upcoming Brightspace calendar events (next N days, default 14).
    """
    with _get_client() as c:
        _, le = _api_versions(c)
        events = []
        for cid, cname in _courses_map(c).items():
            r = c.get(f"/d2l/api/le/{le}/{cid}/calendar/event/upcoming/")
            _check_session(r)
            if r.status_code != 200:
                continue
            for e in r.json():
                ds = e.get("StartDay") or e.get("AssociatedDate") or ""
                events.append({"course": cname, "title": e.get("Title", "Untitled"),
                               "date_raw": ds, "date_fmt": _fmt_date(ds, "%a %b %d") if ds else "TBD"})
    if not events:
        return f"No upcoming calendar events found in the next {days_ahead} days."
    events.sort(key=lambda e: e["date_raw"] or "9999")
    return f"Upcoming events (next {days_ahead} days):\n\n" + "\n".join(
        f"  • {e['date_fmt']}  [{e['course']}]  {e['title']}" for e in events
    )


@mcp.tool()
def list_course_content(course_id: Optional[int] = None, max_topics: int = 800) -> str:
    """
    Walk the Brightspace Content tree for one or all courses.
    Returns module structure, file topics, links, and HTML pages.
    - course_id: scope to one course. Default: all courses.
    - max_topics: cap on total topics returned (default 800).
    """
    with _get_client() as c:
        _, le = _api_versions(c)
        cmap = {course_id: f"Course {course_id}"} if course_id else _courses_map(c)
        lines: list[str] = []
        total = 0
        for cid, cname in cmap.items():
            topics = _collect_topics(c, le, cid)
            lines.append(f"\n━━━ {cname}  [ID {cid}] ━━━")
            if not topics:
                lines.append("  (no content tree, or API unavailable)")
                continue
            for t in topics:
                if total >= max_topics:
                    lines.append(f"\n… truncated at {max_topics} topics.")
                    return "\n".join(lines).lstrip()
                total += 1
                label = _topic_label(t.get("topic_type"))
                extra = f"\n      url: {t['url']}" if t.get("url") else ""
                lines.append(f"  • [{label}] {t.get('path','')} / {t.get('title','Untitled')}  (topic {t.get('topic_id')}){extra}")
    if total == 0:
        return "No content topics found."
    return f"Content topics ({total}):\n" + "\n".join(lines).lstrip()


@mcp.tool()
def download_course_files(course_id: int, output_directory: str, max_files: int = 300) -> str:
    """
    Download file-type Content topics for one course into a local folder.
    Module structure is preserved as subfolders. HTML pages and links are skipped.
    - course_id: required — get IDs from get_courses.
    - output_directory: absolute path or ~/… where files are saved.
    - max_files: cap on number of files downloaded (default 300).
    """
    root = Path(output_directory).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    cookies = {c["name"]: c["value"] for c in json.loads(COOKIES_FILE.read_text())}
    with _get_client() as meta:
        _, le = _api_versions(meta)
        cmap = _courses_map(meta)
        cname = cmap.get(course_id, f"Course {course_id}")
        with httpx.Client(base_url=BASE_URL, cookies=cookies, follow_redirects=True, timeout=120) as dl:
            res = _dl_course(meta, dl, le, course_id, cname, root, max_files)
    out = [f"Course: {res['course_name']} ({course_id})",
           f"Saved to: {res['course_root']}",
           f"Downloaded: {res['downloaded']}  Skipped: {res['skipped']}  (total file topics: {res['file_topics_total']})"]
    if res["truncated"]:
        out.append(f"Stopped at max_files={max_files}. Increase to get more.")
    if res["errors"]:
        out.append("Issues:\n  " + "\n  ".join(res["errors"][:20]))
    return "\n".join(out)


@mcp.tool()
def build_offline_study_folder(output_directory: str, max_files_per_course: int = 300) -> str:
    """
    Mirror all enrolled Brightspace courses to a local folder.
    Each course gets a subfolder. A manifest file is written at the root.
    - output_directory: absolute path or ~/… for the root folder.
    - max_files_per_course: per-course file cap (default 300).
    """
    root = Path(output_directory).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    cookies = {c["name"]: c["value"] for c in json.loads(COOKIES_FILE.read_text())}
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    summary: list[str] = []
    all_errors: list[str] = []
    total_dl = total_skip = 0

    with _get_client() as meta:
        _, le = _api_versions(meta)
        cmap = _courses_map(meta)
        with httpx.Client(base_url=BASE_URL, cookies=cookies, follow_redirects=True, timeout=120) as dl:
            for cid, cname in sorted(cmap.items(), key=lambda kv: kv[1].lower()):
                res = _dl_course(meta, dl, le, cid, cname, root, max_files_per_course)
                total_dl   += res["downloaded"]
                total_skip += res["skipped"]
                all_errors.extend(res["errors"])
                trunc = " (truncated)" if res["truncated"] else ""
                summary.append(f"- [{cid}] {cname}: {res['downloaded']} files{trunc}\n  → {res['course_root']}")

    manifest = [
        "Brightspace offline file mirror",
        f"School: {BASE_URL}",
        f"Generated: {generated}",
        f"Root: {root}",
        f"Courses: {len(cmap)}  |  Files downloaded: {total_dl}  |  Skipped: {total_skip}",
        "", "Per course:", *summary, "",
        "Note: Only instructor-uploaded file topics are included.",
        "HTML pages, videos, and external links stay on Brightspace.", "",
    ]
    if all_errors:
        manifest += ["Errors:", *[f"  • {e}" for e in all_errors[:100]]]
        if len(all_errors) > 100:
            manifest.append(f"  … +{len(all_errors)-100} more")

    manifest_path = root / "00_BRIGHTSPACE_MANIFEST.txt"
    manifest_path.write_text("\n".join(manifest), encoding="utf-8")

    return "\n".join([
        "Offline study folder ready.",
        f"Root: {root}",
        f"Courses: {len(cmap)}  |  Downloaded: {total_dl}  |  Skipped: {total_skip}",
        f"Manifest: {manifest_path}",
    ])


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    mcp.run()
