#!/usr/bin/env python3
"""
USC Brightspace MCP Server for Delilah.

Tools:
  - get_courses              List enrolled courses
  - get_assignments          Upcoming (or all) assignments across courses
  - get_grades               Grade values per course
  - get_announcements        Instructor announcements
  - get_upcoming_events      Brightspace calendar events
  - list_course_content           Outline + topics (files, links, HTML) per course
  - download_course_files         Download file-type topics for one course
  - export_assignment_briefs      Dropbox assignment instructions → markdown
  - sync_course_folder              Files + assignment briefs + agent .md (flat layout)
  - build_offline_study_folder    All enrollments → mirrored folders + manifest

Auth: Run auth.py once to save your USC session cookies.
Re-run auth.py if Delilah reports the session has expired.

MCP config entry for ~/.cursor/mcp.json:
  "brightspace-usc": {
    "command": "python",
    "args": ["/path/to/brightspace-mcp/server.py"]
  }
"""

import json
import os
import re
import sys
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Optional

# Auto-install dependencies if missing
def _ensure(pkg, import_name=None):
    import_name = import_name or pkg
    try:
        __import__(import_name)
    except ImportError:
        os.system(f"{sys.executable} -m pip install {pkg} --break-system-packages -q")


def _ensure_extractor_deps() -> None:
    """Install pypdf + mammoth to ~/.brightspace-mcp/extractor-deps (fast path)."""
    _EXTRACTOR_DEPS.mkdir(parents=True, exist_ok=True)
    if str(_EXTRACTOR_DEPS) not in sys.path:
        sys.path.insert(0, str(_EXTRACTOR_DEPS))
    try:
        import pypdf  # noqa: F401
        import mammoth  # noqa: F401
        return
    except ImportError:
        pass
    os.system(
        f"{sys.executable} -m pip install pypdf mammoth "
        f"--target {_EXTRACTOR_DEPS} --upgrade -q"
    )
    if str(_EXTRACTOR_DEPS) not in sys.path:
        sys.path.insert(0, str(_EXTRACTOR_DEPS))

_ensure("httpx")
_ensure("mcp", "mcp")

import httpx
from mcp.server.fastmcp import FastMCP

# ── Config ────────────────────────────────────────────────────────────────────

BASE_URL = os.environ.get("BRIGHTSPACE_URL", "https://brightspace.usc.edu").rstrip("/")
COOKIES_FILE = Path.home() / ".brightspace-mcp" / "usc-session.json"
# Reading extractors live outside OneDrive venv (pip to OneDrive is painfully slow)
_EXTRACTOR_DEPS = Path.home() / ".brightspace-mcp" / "extractor-deps"
if _EXTRACTOR_DEPS.exists() and str(_EXTRACTOR_DEPS) not in sys.path:
    sys.path.insert(0, str(_EXTRACTOR_DEPS))

mcp = FastMCP("USC Brightspace")

# ── Session helpers ───────────────────────────────────────────────────────────

def _get_client() -> httpx.Client:
    """Return an httpx client loaded with saved USC session cookies."""
    if not COOKIES_FILE.exists():
        raise RuntimeError(
            "Not authenticated with USC Brightspace. "
            "Run: python auth.py (in the brightspace-mcp folder) to log in."
        )
    cookies_list = json.loads(COOKIES_FILE.read_text())
    cookies = {c["name"]: c["value"] for c in cookies_list}
    return httpx.Client(
        base_url=BASE_URL,
        cookies=cookies,
        follow_redirects=False,
        timeout=20,
    )


def _check_session(resp: httpx.Response) -> None:
    """Detect session expiry (redirect to login page) and raise a clear error."""
    if resp.status_code in (301, 302, 303, 307, 308):
        loc = resp.headers.get("location", "").lower()
        if "login" in loc or "saml" in loc or "sso" in loc:
            raise RuntimeError(
                "USC Brightspace session expired. "
                "Run: python auth.py to re-authenticate."
            )


# Cached LP / LE API versions from GET /d2l/api/versions/ (USC does not accept "1.x").
_LP_VER: Optional[str] = None
_LE_VER: Optional[str] = None


def _lp_le_versions(client: httpx.Client) -> tuple[str, str]:
    """Resolve Brightspace LP and LE product versions (LatestVersion)."""
    global _LP_VER, _LE_VER
    if _LP_VER is not None and _LE_VER is not None:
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
        raise RuntimeError("Could not read lp/le versions from /d2l/api/versions/.")
    _LP_VER, _LE_VER = lp, le
    return lp, le


def _fs_safe_segment(name: str, max_len: int = 120) -> str:
    """Sanitize a single path segment for local filesystem writes."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip()
    return cleaned[:max_len] if cleaned else "untitled"


def _get_courses_map(client: httpx.Client) -> dict[int, str]:
    """Return {orgUnitId: courseName} for all enrolled courses."""
    lp, _ = _lp_le_versions(client)
    resp = client.get(
        f"/d2l/api/lp/{lp}/enrollments/myenrollments/",
        params={"orgUnitTypeId": 3},
    )
    _check_session(resp)
    resp.raise_for_status()
    items = resp.json().get("Items", [])
    return {item["OrgUnit"]["Id"]: item["OrgUnit"]["Name"] for item in items}


def _topic_type_label(tt: Optional[int]) -> str:
    if tt == 1:
        return "file"
    if tt == 2:
        return "content"
    if tt == 3:
        return "link"
    if tt is None:
        return "unknown"
    return f"type-{tt}"


def _walk_course_topics(
    client: httpx.Client,
    le_ver: str,
    org_id: int,
    children: list,
    path_parts: list[str],
    acc: list[dict],
) -> None:
    """Flatten Content topics under modules (recursive)."""
    for node in children:
        nt = node.get("Type")
        if nt == 1:
            tid = node.get("Id")
            meta = dict(node)
            if tid is not None and meta.get("TopicType") is None:
                tr = client.get(f"/d2l/api/le/{le_ver}/{org_id}/content/topics/{tid}")
                _check_session(tr)
                if tr.status_code == 200:
                    full = tr.json()
                    meta["TopicType"] = full.get("TopicType")
                    if full.get("Url"):
                        meta["Url"] = full["Url"]
                    if full.get("Title"):
                        meta["Title"] = full["Title"]
            acc.append(
                {
                    "path": "/".join(path_parts),
                    "title": meta.get("Title", "Untitled"),
                    "topic_id": tid,
                    "topic_type": meta.get("TopicType"),
                    "url": meta.get("Url"),
                }
            )
        elif nt == 0:
            mid = node["Id"]
            title = node.get("Title", "Module")
            sub_path = path_parts + [title]
            resp = client.get(f"/d2l/api/le/{le_ver}/{org_id}/content/modules/{mid}/structure/")
            _check_session(resp)
            if resp.status_code != 200:
                continue
            sub_children = resp.json()
            if isinstance(sub_children, list):
                _walk_course_topics(client, le_ver, org_id, sub_children, sub_path, acc)


def _collect_course_topics(client: httpx.Client, le_ver: str, org_id: int) -> list[dict]:
    roots = client.get(f"/d2l/api/le/{le_ver}/{org_id}/content/root/")
    _check_session(roots)
    if roots.status_code != 200:
        return []
    acc: list[dict] = []
    for root in roots.json():
        root_title = root.get("Title", "Content")
        structure = root.get("Structure") or []
        _walk_course_topics(client, le_ver, org_id, structure, [root_title], acc)
    return acc


class _HTMLTextExtractor(HTMLParser):
    """Minimal HTML → plain text for Brightspace reading pages."""

    def __init__(self):
        super().__init__()
        self._chunks: list[str] = []
        self._skip = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip = True
        elif tag in ("p", "br", "div", "li", "h1", "h2", "h3", "h4"):
            self._chunks.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = False

    def handle_data(self, data):
        if not self._skip:
            self._chunks.append(data)

    def text(self) -> str:
        raw = "".join(self._chunks)
        raw = re.sub(r"[ \t]+\n", "\n", raw)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        return raw.strip()


def _html_to_text(html: str) -> str:
    parser = _HTMLTextExtractor()
    parser.feed(html or "")
    return parser.text()


_READING_ASSET_EXTS = {".pdf", ".docx", ".doc"}
_THIN_WRAPPER_MAX_BYTES = 2500


def _ext_from_response(resp: httpx.Response, url: str = "") -> str:
    ct = (resp.headers.get("content-type") or "").lower()
    url_path = Path(url.split("?")[0]) if url else Path()
    if "pdf" in ct:
        return ".pdf"
    if "wordprocessingml" in ct or "msword" in ct:
        return ".docx"
    if "spreadsheetml" in ct or "excel" in ct:
        return ".xlsx"
    if "presentationml" in ct:
        return ".pptx"
    if "html" in ct:
        return ".html"
    if url_path.suffix:
        return url_path.suffix.lower()
    return ""


def _topic_filename(title: str, ext: str) -> str:
    """Brightspace topic title → filesystem name (agents see this in Finder)."""
    ext = ext if ext.startswith(".") else f".{ext}" if ext else ""
    return _fs_safe_segment(title) + ext


_MAX_PDF_EXTRACT_MB = 12
_MAX_PDF_PAGES = 60


def _extract_pdf_text(path: Path) -> str:
    _ensure_extractor_deps()
    from pypdf import PdfReader

    size_mb = path.stat().st_size / (1024 * 1024)
    if size_mb > _MAX_PDF_EXTRACT_MB:
        return (
            f"_(PDF is {size_mb:.1f}MB — skipped auto-extract. Open `{path.name}`.)_"
        )

    reader = PdfReader(str(path))
    parts: list[str] = []
    for i, page in enumerate(reader.pages):
        if i >= _MAX_PDF_PAGES:
            parts.append(f"\n\n_(Extract truncated at {_MAX_PDF_PAGES} pages.)_")
            break
        try:
            text = page.extract_text() or ""
        except Exception:
            continue
        if text.strip():
            parts.append(text.strip())
    body = "\n\n".join(parts).strip()
    if not body:
        return f"_(Could not extract text from `{path.name}` — open the PDF.)_"
    return body


def _extract_docx_markdown(path: Path) -> str:
    _ensure_extractor_deps()
    import mammoth

    with path.open("rb") as f:
        result = mammoth.convert_to_markdown(f)
    return (result.value or "").strip()


def _extract_asset_body(asset: Path) -> str:
    ext = asset.suffix.lower()
    if ext == ".pdf":
        return _extract_pdf_text(asset)
    if ext in (".docx", ".doc"):
        return _extract_docx_markdown(asset)
    if ext in (".xlsx", ".xls"):
        return (
            "_(Spreadsheet — open the source file; cell text is not auto-extracted yet.)_"
        )
    return ""


def _write_agent_markdown(
    title: str,
    asset_paths: list[Path],
    body: str,
    *,
    note: str = "",
) -> Path:
    """Write agent-readable .md beside the primary reading (same stem as first asset)."""
    primary = asset_paths[0]
    md_path = primary.with_suffix(".md")
    synced = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    lines = [
        "---",
        f"title: {title}",
        f"source_files: {', '.join(p.name for p in asset_paths)}",
        f"synced_at: {synced}",
        "agent_readable: true",
        "---",
        "",
        f"# {title}",
        "",
        "## Source files",
        "",
    ]
    for p in asset_paths:
        lines.append(f"- `{p.name}`")
    lines.append("")
    if note:
        lines.append(note.strip())
        lines.append("")
    lines.append("## Full text")
    lines.append("")
    lines.append(body.strip() if body.strip() else "_(No extractable text — open source file.)_")
    lines.append("")

    md_path.write_text("\n".join(lines), encoding="utf-8")
    return md_path


def _port_asset_to_agent_md(asset: Path, title: Optional[str] = None) -> Optional[Path]:
    """Extract PDF/DOCX (etc.) into a .md with the same stem for agents."""
    if asset.suffix.lower() not in _READING_ASSET_EXTS:
        return None
    reading_title = title or asset.stem
    try:
        body = _extract_asset_body(asset)
    except Exception as exc:
        body = f"_(Extraction failed: {exc})_"
    return _write_agent_markdown(reading_title, [asset], body)


def _html_file_to_markdown(path: Path, linked_assets: Optional[list[Path]] = None) -> Path:
    """Agent .md for an HTML topic (link hub or resolved wrapper)."""
    if linked_assets:
        parts: list[str] = []
        for asset in linked_assets:
            if asset.suffix.lower() in _READING_ASSET_EXTS:
                try:
                    parts.append(f"### {asset.name}\n\n{_extract_asset_body(asset)}")
                except Exception as exc:
                    parts.append(f"### {asset.name}\n\n_(Extraction failed: {exc})_")
            else:
                parts.append(f"### {asset.name}\n\n_(Open `{asset.name}` directly.)_")
        note = "Brightspace served this topic as HTML linking to the files above."
        return _write_agent_markdown(path.stem, linked_assets, "\n\n".join(parts), note=note)

    text = _html_to_text(path.read_text(encoding="utf-8", errors="replace"))
    links_path = path.with_name(path.stem + "_links.md")
    extra = ""
    if links_path.exists():
        extra = (
            f"\n\n## External links\n\n"
            f"See `{links_path.name}` for off-site readings (videos, blogs).\n"
        )
    return _write_agent_markdown(
        path.stem,
        [path],
        text + extra,
        note="Brightspace HTML reading page (link hub or inline text).",
    )


# PDF/DOC/XLS linked from HTML wrapper topics (e.g. Hansen excerpt page → .pdf)
_LINKED_COURSE_FILE_RE = re.compile(
    r'href=["\'](?:https://brightspace\.usc\.edu)?(/content/enforced/[^"\']+\.(?:pdf|docx?|xlsx?|pptx?))',
    re.I,
)
_EXTERNAL_LINK_RE = re.compile(r'href=["\'](https?://[^"\']+)["\']', re.I)


def _download_linked_course_files(dl: httpx.Client, html_path: Path) -> list[Path]:
    """Download course files linked from an HTML topic; return local paths saved.

    Thin wrapper (one link, small HTML) → `{reading-title}.pdf` and delete .html.
    Multi-link page → `{reading-title} - {asset-name}.ext` siblings.
    """
    try:
        html = html_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    matches = list(_LINKED_COURSE_FILE_RE.finditer(html))
    if not matches:
        return []

    thin_wrapper = len(html.encode("utf-8")) < _THIN_WRAPPER_MAX_BYTES and len(matches) == 1
    saved: list[Path] = []
    seen: set[str] = set()

    for match in matches:
        rel = match.group(1).split("?")[0]
        if rel in seen:
            continue
        seen.add(rel)

        src_name = Path(rel).name
        src_ext = Path(src_name).suffix.lower()
        if thin_wrapper:
            dest = html_path.with_suffix(src_ext)
        else:
            label = _fs_safe_segment(Path(src_name).stem)
            dest = html_path.parent / f"{html_path.stem} - {label}{src_ext}"

        if not dest.exists() or dest.stat().st_size <= 500:
            resp = dl.get(rel)
            if resp.status_code != 200 or len(resp.content) < 500:
                continue
            try:
                dest.write_bytes(resp.content)
            except OSError:
                continue

        if dest.exists() and dest.stat().st_size > 500:
            saved.append(dest)

    if thin_wrapper and saved and html_path.exists():
        html_path.unlink()

    return saved


def _extract_external_links_markdown(html_path: Path) -> Optional[Path]:
    """For link-hub reading pages, save outbound URLs as a checklist."""
    try:
        html = html_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    links: list[str] = []
    for match in _EXTERNAL_LINK_RE.finditer(html):
        url = match.group(1)
        if "brightspace.usc.edu" in url or "urldefense.com" in url:
            continue
        if url not in links:
            links.append(url)

    if len(links) < 2:
        return None

    dest = html_path.with_name(html_path.stem + "_links.md")
    lines = [
        f"# {html_path.stem} — external links\n",
        "_Full article/video text lives off-site — open each URL._\n",
    ]
    for i, url in enumerate(links, 1):
        lines.append(f"{i}. {url}")
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dest


def _process_html_topic(dl: httpx.Client, html_path: Path) -> None:
    """Resolve HTML wrappers, link hubs, and write agent .md."""
    title = html_path.stem
    linked = _download_linked_course_files(dl, html_path)
    if html_path.exists():
        _extract_external_links_markdown(html_path)

    if linked:
        if len(linked) == 1 and linked[0].suffix.lower() in _READING_ASSET_EXTS:
            _port_asset_to_agent_md(linked[0], title=title)
        else:
            parts: list[str] = []
            for asset in linked:
                if asset.suffix.lower() in _READING_ASSET_EXTS:
                    try:
                        parts.append(f"### {asset.name}\n\n{_extract_asset_body(asset)}")
                    except Exception as exc:
                        parts.append(f"### {asset.name}\n\n_(Extraction failed: {exc})_")
                else:
                    parts.append(f"### {asset.name}\n\n_(Open `{asset.name}` directly.)_")
            _write_agent_markdown(
                title,
                linked,
                "\n\n".join(parts),
                note="Brightspace HTML topic linking to multiple course files.",
            )
    elif html_path.exists():
        _html_file_to_markdown(html_path)


def _postprocess_course_readings(course_root: Path, dl: httpx.Client) -> dict[str, int]:
    """After file download: resolve HTML wrappers + port all readings to agent .md."""
    _ensure_extractor_deps()
    stats = {"html": 0, "assets": 0, "errors": 0}

    for html_path in sorted(course_root.rglob("*.html")):
        try:
            _process_html_topic(dl, html_path)
            stats["html"] += 1
        except Exception:
            stats["errors"] += 1

    for asset in sorted(course_root.rglob("*")):
        if not asset.is_file():
            continue
        if asset.suffix.lower() not in _READING_ASSET_EXTS:
            continue
        if "_tid" in asset.stem:
            continue
        md_path = asset.with_suffix(".md")
        try:
            refresh = not md_path.exists()
            if md_path.exists():
                head = md_path.read_text(encoding="utf-8", errors="replace")[:500]
                refresh = (
                    "agent_readable: true" not in head
                    or "Extraction failed" in head
                    or md_path.stat().st_mtime < asset.stat().st_mtime
                )
            if refresh:
                _port_asset_to_agent_md(asset)
                stats["assets"] += 1
        except Exception:
            stats["errors"] += 1

    return stats


def _filename_for_topic(topic: dict, content_type: str) -> str:
    """Pick a filename for a downloaded topic."""
    url = topic.get("url") or ""
    base = Path(url.split("?")[0]).name if url else ""
    if base and base not in (".", "/"):
        return _fs_safe_segment(base)
    title = topic.get("title") or "file"
    ext = ""
    ct = (content_type or "").lower()
    if "pdf" in ct:
        ext = ".pdf"
    elif "wordprocessingml" in ct or "msword" in ct:
        ext = ".docx"
    elif "spreadsheetml" in ct or "excel" in ct:
        ext = ".xlsx"
    elif "presentationml" in ct:
        ext = ".pptx"
    elif "zip" in ct:
        ext = ".zip"
    elif "text/plain" in ct:
        ext = ".txt"
    return _fs_safe_segment(title) + ext


def _export_assignment_briefs_core(
    client: httpx.Client,
    le_ver: str,
    course_id: int,
    assignments_dir: Path,
) -> dict[str, Any]:
    """Write each dropbox folder's CustomInstructions to assignments/_briefs/*.md."""
    briefs_dir = assignments_dir / "_briefs"
    briefs_dir.mkdir(parents=True, exist_ok=True)

    resp = client.get(f"/d2l/api/le/{le_ver}/{course_id}/dropbox/folders/")
    _check_session(resp)
    if resp.status_code != 200:
        return {"written": 0, "errors": [f"dropbox folders HTTP {resp.status_code}"]}

    written = 0
    errors: list[str] = []
    for folder in resp.json():
        name = folder.get("Name", "Untitled")
        due = folder.get("DueDate") or ""
        instr = (folder.get("CustomInstructions") or {}).get("Text") or ""
        if not instr.strip():
            continue
        fname = _fs_safe_segment(name) + ".md"
        dest = briefs_dir / fname
        due_line = _fmt_date(due) if due else "No due date"
        body = (
            f"# {name}\n\n"
            f"**Course ID:** {course_id}  \n"
            f"**Due:** {due_line}  \n"
            f"**Source:** Brightspace Dropbox\n\n"
            f"---\n\n{instr.strip()}\n"
        )
        try:
            dest.write_text(body, encoding="utf-8")
            written += 1
        except OSError as e:
            errors.append(f"{name}: {e}")

    return {"written": written, "briefs_dir": briefs_dir, "errors": errors}


def _download_course_files_core(
    client_meta: httpx.Client,
    dl: httpx.Client,
    le_ver: str,
    course_id: int,
    cname: str,
    root: Path,
    max_files: int,
    flat: bool = False,
    html_to_markdown: bool = True,
) -> dict[str, Any]:
    """Pull TopicType-1 files. flat=True writes Week N/… directly under root."""
    topics = _collect_course_topics(client_meta, le_ver, course_id)
    all_file_topics = [
        t for t in topics if t.get("topic_type") == 1 and t.get("topic_id") is not None
    ]
    truncated = len(all_file_topics) > max_files
    file_topics = all_file_topics[:max_files]

    if flat:
        course_root = root
    else:
        slug = _fs_safe_segment(f"{course_id}_{cname}")[:150]
        course_root = root / slug
    course_root.mkdir(parents=True, exist_ok=True)

    downloaded = 0
    skipped = 0
    errors: list[str] = []

    for t in file_topics:
        tid = t["topic_id"]
        rel = [_fs_safe_segment(p) for p in (t.get("path") or "").split("/") if p.strip()]
        folder = course_root.joinpath(*rel) if rel else course_root
        folder.mkdir(parents=True, exist_ok=True)

        resp = dl.get(f"/d2l/api/le/{le_ver}/{course_id}/content/topics/{tid}/file")
        _check_session(resp)
        if resp.status_code != 200:
            errors.append(f"{cname} / {t.get('title')}: HTTP {resp.status_code}")
            skipped += 1
            continue

        title = t.get("title") or "Untitled"
        url = t.get("url") or ""
        ext = _ext_from_response(resp, url) or Path(_filename_for_topic(t, resp.headers.get("content-type", ""))).suffix
        fname = _topic_filename(title, ext)
        dest = folder / fname

        try:
            if not dest.exists() or dest.stat().st_size != len(resp.content):
                dest.write_bytes(resp.content)
                downloaded += 1
            elif dest.suffix.lower() == ".html":
                downloaded += 1
        except OSError as e:
            errors.append(f"{cname} / {fname}: {e}")
            skipped += 1
            continue

    post = {"html": 0, "assets": 0, "errors": 0}
    if html_to_markdown:
        try:
            post = _postprocess_course_readings(course_root, dl)
        except Exception as e:
            errors.append(f"postprocess: {e}")

    return {
        "course_id": course_id,
        "course_name": cname,
        "course_root": course_root,
        "downloaded": downloaded,
        "skipped": skipped,
        "errors": errors,
        "truncated": truncated,
        "file_topics_total": len(all_file_topics),
        "postprocess": post,
    }


def _fmt_date(iso: str, fmt: str = "%a %b %d at %I:%M %p") -> str:
    """Parse an ISO-8601 date string and return a human-readable version."""
    if not iso:
        return "No date"
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return dt.strftime(fmt)
    except Exception:
        return iso


# ── Tools ─────────────────────────────────────────────────────────────────────

@mcp.tool()
def get_courses() -> str:
    """
    List Iain's currently enrolled USC Brightspace courses.
    Returns course names, codes, and internal IDs (needed for course-specific queries).
    """
    with _get_client() as client:
        lp, _ = _lp_le_versions(client)
        resp = client.get(
            f"/d2l/api/lp/{lp}/enrollments/myenrollments/",
            params={"orgUnitTypeId": 3},
        )
        _check_session(resp)
        resp.raise_for_status()
        items = resp.json().get("Items", [])

    if not items:
        return "No enrolled courses found."

    lines = ["Enrolled courses:\n"]
    for item in items:
        org = item.get("OrgUnit", {})
        name = org.get("Name", "Unknown")
        code = org.get("Code", "")
        org_id = org.get("Id", "")
        code_str = f" ({code})" if code else ""
        lines.append(f"  • {name}{code_str}  [ID: {org_id}]")

    return "\n".join(lines)


@mcp.tool()
def get_assignments(
    course_id: Optional[int] = None,
    upcoming_only: bool = True,
) -> str:
    """
    Get assignments from USC Brightspace.
    - course_id: restrict to a single course (use ID from get_courses). Default: all courses.
    - upcoming_only: if True (default), only return assignments not yet past due.
    """
    now = datetime.now(timezone.utc)

    with _get_client() as client:
        _, le_ver = _lp_le_versions(client)
        if course_id:
            course_map = {course_id: f"Course {course_id}"}
        else:
            course_map = _get_courses_map(client)

        all_assignments = []

        for cid, cname in course_map.items():
            resp = client.get(f"/d2l/api/le/{le_ver}/{cid}/dropbox/folders/")
            _check_session(resp)
            if resp.status_code != 200:
                continue

            for folder in resp.json():
                due_str = folder.get("DueDate") or ""
                name = folder.get("Name", "Untitled")

                if upcoming_only and due_str:
                    try:
                        due_dt = datetime.fromisoformat(due_str.replace("Z", "+00:00"))
                        if due_dt < now:
                            continue
                    except Exception:
                        pass

                all_assignments.append(
                    {
                        "course": cname,
                        "name": name,
                        "due_raw": due_str,
                        "due_fmt": _fmt_date(due_str) if due_str else "No due date",
                    }
                )

    if not all_assignments:
        label = "upcoming" if upcoming_only else "any"
        return f"No {label} assignments found."

    all_assignments.sort(key=lambda a: a["due_raw"] or "9999")

    label = "Upcoming assignments" if upcoming_only else "All assignments"
    lines = [f"{label}:\n"]
    for a in all_assignments:
        lines.append(f"  • [{a['course']}] {a['name']}\n    Due: {a['due_fmt']}")

    return "\n".join(lines)


@mcp.tool()
def get_grades(course_id: Optional[int] = None) -> str:
    """
    Get grade values from USC Brightspace.
    - course_id: restrict to a single course. Default: all courses.
    """
    with _get_client() as client:
        _, le_ver = _lp_le_versions(client)
        if course_id:
            course_map = {course_id: f"Course {course_id}"}
        else:
            course_map = _get_courses_map(client)

        output_sections = []

        for cid, cname in course_map.items():
            resp = client.get(f"/d2l/api/le/{le_ver}/{cid}/grades/values/myGradeValues/")
            _check_session(resp)
            if resp.status_code != 200:
                continue

            payload = resp.json()
            # Brightspace can return a bare list or a paged object wrapper.
            if isinstance(payload, list):
                objects = payload
            elif isinstance(payload, dict):
                objects = payload.get("Objects")
                if objects is None:
                    objects = payload.get("Items") or []
                if not isinstance(objects, list):
                    objects = []
            else:
                objects = []

            if not objects:
                continue

            lines = [f"\n{cname}:"]
            for g in objects:
                if not isinstance(g, dict):
                    lines.append(f"  • (non-object row): {g!r}")
                    continue
                gname = g.get("GradeObjectName", "Unknown")
                pts_num = g.get("PointsNumerator")
                pts_den = g.get("PointsDenominator")
                display = g.get("DisplayedGrade", "")

                if pts_num is not None and pts_den:
                    lines.append(f"  • {gname}: {pts_num}/{pts_den}  ({display})")
                elif display:
                    lines.append(f"  • {gname}: {display}")
                else:
                    lines.append(f"  • {gname}: not yet graded")

            output_sections.append("\n".join(lines))

    if not output_sections:
        return "No grade data found (courses may not have published grades yet)."

    return "Grades:\n" + "\n".join(output_sections)


@mcp.tool()
def get_announcements(
    course_id: Optional[int] = None,
    limit: int = 10,
) -> str:
    """
    Get instructor announcements from USC Brightspace.
    - course_id: restrict to a single course. Default: all courses.
    - limit: max number of announcements to return (default 10, newest first).
    """
    with _get_client() as client:
        _, le_ver = _lp_le_versions(client)
        if course_id:
            course_map = {course_id: f"Course {course_id}"}
        else:
            course_map = _get_courses_map(client)

        all_news = []

        for cid, cname in course_map.items():
            resp = client.get(f"/d2l/api/le/{le_ver}/{cid}/news/")
            _check_session(resp)
            if resp.status_code != 200:
                continue

            for item in resp.json():
                body = item.get("Body", {})
                body_text = (body.get("Text") or body.get("Html") or "").strip()
                # Strip HTML tags crudely if present
                body_text = re.sub(r"<[^>]+>", " ", body_text)
                body_text = " ".join(body_text.split())[:300]

                all_news.append(
                    {
                        "course": cname,
                        "title": item.get("Title", "Untitled"),
                        "date_raw": item.get("StartDate", ""),
                        "date_fmt": _fmt_date(item.get("StartDate", ""), "%b %d"),
                        "body": body_text,
                    }
                )

    if not all_news:
        return "No announcements found."

    all_news.sort(key=lambda x: x["date_raw"], reverse=True)
    all_news = all_news[:limit]

    lines = [f"Recent announcements (up to {limit}):\n"]
    for n in all_news:
        lines.append(f"[{n['course']}] {n['title']}  ({n['date_fmt']})")
        if n["body"]:
            preview = n["body"]
            if len(preview) >= 300:
                preview += "..."
            lines.append(f"  {preview}")
        lines.append("")

    return "\n".join(lines).rstrip()


@mcp.tool()
def get_upcoming_events(days_ahead: int = 14) -> str:
    """
    Get upcoming calendar events from USC Brightspace (next N days, default 14).
    Covers academic deadlines, class sessions, and course-posted events.
    """
    with _get_client() as client:
        _, le_ver = _lp_le_versions(client)
        course_map = _get_courses_map(client)
        all_events = []

        for cid, cname in course_map.items():
            resp = client.get(f"/d2l/api/le/{le_ver}/{cid}/calendar/event/upcoming/")
            _check_session(resp)
            if resp.status_code != 200:
                continue

            for evt in resp.json():
                date_str = evt.get("StartDay") or evt.get("AssociatedDate") or ""
                all_events.append(
                    {
                        "course": cname,
                        "title": evt.get("Title", "Untitled"),
                        "date_raw": date_str,
                        "date_fmt": _fmt_date(date_str, "%a %b %d") if date_str else "TBD",
                    }
                )

    if not all_events:
        return f"No upcoming calendar events found in the next {days_ahead} days."

    all_events.sort(key=lambda e: e["date_raw"] or "9999")

    lines = [f"Upcoming events (next {days_ahead} days):\n"]
    for e in all_events:
        lines.append(f"  • {e['date_fmt']}  [{e['course']}]  {e['title']}")

    return "\n".join(lines)


@mcp.tool()
def list_course_content(
    course_id: Optional[int] = None,
    max_topics: int = 800,
) -> str:
    """
    Walk Content for enrolled course(s): modules, file topics, links, and HTML topics.
    Use course_id from get_courses to scope one shell; omit for all enrollments.
    Large courses are capped at max_topics (default 800).
    """
    lines_out: list[str] = []

    with _get_client() as client:
        _, le_ver = _lp_le_versions(client)
        if course_id:
            cmap = {course_id: f"Course {course_id}"}
        else:
            cmap = _get_courses_map(client)

        total = 0
        for cid, cname in cmap.items():
            topics = _collect_course_topics(client, le_ver, cid)
            lines_out.append(f"\n━━━ {cname}  [orgUnitId {cid}] ━━━")
            if not topics:
                lines_out.append("  (no Content tree, or API blocked)")
                continue
            for t in topics:
                if total >= max_topics:
                    lines_out.append(f"\n… truncated at {max_topics} topics total.")
                    return "\n".join(lines_out).lstrip()
                total += 1
                tt = t.get("topic_type")
                label = _topic_type_label(tt)
                tid = t.get("topic_id")
                path = t.get("path") or ""
                title = t.get("title") or "Untitled"
                url = t.get("url") or ""
                extra = ""
                if url:
                    extra = f"\n      url: {url}"
                lines_out.append(f"  • [{label}] {path} / {title}  (topic {tid}){extra}")

    if total == 0:
        return "No content topics found (check course_id or Brightspace session)."
    lines_out.insert(0, f"Content topics ({total}):\n")
    return "\n".join(lines_out).rstrip()


@mcp.tool()
def download_course_files(
    course_id: int,
    output_directory: str,
    max_files: int = 300,
    flat: bool = True,
) -> str:
    """
    Download file-type Content topics (TopicType 1) for one course into a local folder.
    - flat=True (default): Week 1/, Syllabus/, etc. directly under output_directory.
    - flat=False: legacy layout with an extra {course_id}_{name}/ wrapper folder.
    HTML topics also get a readable .md companion. Dropbox assignments are NOT included;
    use export_assignment_briefs or sync_course_folder.
    """
    root = Path(output_directory).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)

    cookies_list = json.loads(COOKIES_FILE.read_text())
    cookies = {c["name"]: c["value"] for c in cookies_list}

    with _get_client() as meta_client:
        _, le_ver = _lp_le_versions(meta_client)
        cmap = _get_courses_map(meta_client)
        cname = cmap.get(course_id, f"Course {course_id}")

        with httpx.Client(
            base_url=BASE_URL,
            cookies=cookies,
            follow_redirects=True,
            timeout=120.0,
        ) as dl:
            result = _download_course_files_core(
                meta_client,
                dl,
                le_ver,
                course_id,
                cname,
                root,
                max_files,
                flat=flat,
            )

    msg = [
        f"Course: {result['course_name']} ({course_id})",
        f"Saved under: {result['course_root']}",
        f"Downloaded {result['downloaded']} file topic(s). Skipped {result['skipped']}.",
        f"(File topics in course: {result['file_topics_total']})",
        "Readings: PDF/DOC saved under topic title; agent .md includes extracted full text.",
    ]
    post = result.get("postprocess") or {}
    if post:
        msg.append(
            f"Post-process: {post.get('html', 0)} HTML topic(s), "
            f"{post.get('assets', 0)} asset(s) ported to .md."
        )
    if result["truncated"]:
        msg.append(f"(Stopped at max_files={max_files}; increase if needed.)")
    if result["errors"]:
        msg.append("Issues:\n  " + "\n  ".join(result["errors"][:20]))
        if len(result["errors"]) > 20:
            msg.append(f"  … +{len(result['errors']) - 20} more")
    return "\n".join(msg)


@mcp.tool()
def export_assignment_briefs(
    course_id: int,
    output_directory: str,
) -> str:
    """
    Export Brightspace Dropbox assignment instructions to markdown.
    Writes to {output_directory}/assignments/_briefs/*.md
    """
    root = Path(output_directory).expanduser().resolve()
    assignments_dir = root / "assignments"
    assignments_dir.mkdir(parents=True, exist_ok=True)

    with _get_client() as client:
        _, le_ver = _lp_le_versions(client)
        result = _export_assignment_briefs_core(client, le_ver, course_id, assignments_dir)

    lines = [
        f"Assignment briefs written: {result['written']}",
        f"Location: {result['briefs_dir']}",
    ]
    if result.get("errors"):
        lines.append("Issues:\n  " + "\n  ".join(result["errors"]))
    return "\n".join(lines)


@mcp.tool()
def sync_course_folder(
    course_id: int,
    output_directory: str,
    max_files: int = 300,
) -> str:
    """
    One-shot sync for a course folder: flat file downloads (with .md for HTML topics)
    plus assignment briefs under assignments/_briefs/.
    Pass output_directory = your course root (e.g. .../292674_... MOR-530.../).
    """
    root = Path(output_directory).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    assignments_dir = root / "assignments"
    assignments_dir.mkdir(parents=True, exist_ok=True)

    cookies_list = json.loads(COOKIES_FILE.read_text())
    cookies = {c["name"]: c["value"] for c in cookies_list}

    with _get_client() as meta_client:
        _, le_ver = _lp_le_versions(meta_client)
        cmap = _get_courses_map(meta_client)
        cname = cmap.get(course_id, f"Course {course_id}")

        with httpx.Client(
            base_url=BASE_URL,
            cookies=cookies,
            follow_redirects=True,
            timeout=120.0,
        ) as dl:
            files_result = _download_course_files_core(
                meta_client,
                dl,
                le_ver,
                course_id,
                cname,
                root,
                max_files,
                flat=True,
            )
        briefs_result = _export_assignment_briefs_core(
            meta_client, le_ver, course_id, assignments_dir
        )

    post = files_result.get("postprocess") or {}
    return "\n".join(
        [
            f"Synced: {cname} ({course_id})",
            f"Course root: {root}",
            f"Files downloaded: {files_result['downloaded']} (skipped {files_result['skipped']})",
            f"Assignment briefs: {briefs_result['written']} → {briefs_result['briefs_dir']}",
            (
                f"Agent markdown: {post.get('html', 0)} HTML + {post.get('assets', 0)} PDF/DOC "
                f"→ .md with extracted text (same filename stem as reading)."
            ),
            "Layout: Week N/ + Syllabus/ + assignments/_briefs/",
            "HTML link wrappers become titled PDFs; link hubs get Readings_links.md + inline URLs in .md.",
        ]
    )


@mcp.tool()
def build_offline_study_folder(
    output_directory: str,
    max_files_per_course: int = 300,
) -> str:
    """
    Create / refresh an offline study mirror: every enrolled Brightspace shell gets a subfolder
    with all downloadable file topics (TopicType 1). Writes 00_BRIGHTSPACE_MANIFEST.txt at the root.

    Pass output_directory as an absolute path or ~/. Same limits as download_course_files per course.
    """
    root = Path(output_directory).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)

    cookies_list = json.loads(COOKIES_FILE.read_text())
    cookies = {c["name"]: c["value"] for c in cookies_list}

    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    summary_rows: list[str] = []
    all_errors: list[str] = []
    total_dl = 0
    total_skip = 0
    courses_hit = 0

    with _get_client() as meta_client:
        _, le_ver = _lp_le_versions(meta_client)
        cmap = _get_courses_map(meta_client)

        with httpx.Client(
            base_url=BASE_URL,
            cookies=cookies,
            follow_redirects=True,
            timeout=120.0,
        ) as dl:
            for course_id, cname in sorted(cmap.items(), key=lambda kv: kv[1].lower()):
                courses_hit += 1
                result = _download_course_files_core(
                    meta_client,
                    dl,
                    le_ver,
                    course_id,
                    cname,
                    root,
                    max_files_per_course,
                )
                total_dl += result["downloaded"]
                total_skip += result["skipped"]
                all_errors.extend(result["errors"])
                trunc_note = " (truncated)" if result["truncated"] else ""
                summary_rows.append(
                    f"- [{course_id}] {result['downloaded']} saved / "
                    f"{result['file_topics_total']} file topics{trunc_note}\n  → {result['course_root']}"
                )

    manifest = [
        "USC Brightspace — offline file mirror",
        f"Generated: {generated}",
        f"Root: {root}",
        f"Courses processed: {courses_hit}",
        f"Total files downloaded: {total_dl}",
        f"Total skips / failures: {total_skip}",
        "",
        "Per course:",
        *summary_rows,
        "",
        "Note: Only instructor-uploaded files (Content file topics) are included.",
        "Pages, videos, and external links stay on Brightspace.",
        "",
    ]
    if all_errors:
        manifest.append("Errors / HTTP skips:")
        manifest.extend(f"  • {e}" for e in all_errors[:100])
        if len(all_errors) > 100:
            manifest.append(f"  … +{len(all_errors) - 100} more")

    manifest_path = root / "00_BRIGHTSPACE_MANIFEST.txt"
    manifest_path.write_text("\n".join(manifest), encoding="utf-8")

    out = [
        f"Offline study folder ready.",
        f"Root: {root}",
        f"Courses: {courses_hit}  |  Files downloaded: {total_dl}  |  Skipped: {total_skip}",
        f"Manifest: {manifest_path}",
    ]
    if total_skip or all_errors:
        out.append(f"(See manifest for per-course paths and any errors; {len(all_errors)} issue lines.)")
    return "\n".join(out)

if __name__ == "__main__":
    mcp.run()
