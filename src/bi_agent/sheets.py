"""Import a Google Sheet from its link, and refresh it later.

The sheet must be shared as "Anyone with the link can view". The server downloads that one
tab as CSV from Google and nowhere else:

- only https links on docs.google.com with a /spreadsheets/d/<id> path are accepted;
- the server builds the export address itself from the sheet id and tab id, so nothing
  else from the pasted link is fetched;
- redirects are followed only to Google's own download hosts (*.googleusercontent.com,
  docs.google.com), over https;
- downloads stop at the upload size limit and after 20 seconds.

Where each dataset came from is kept in ``sources.json`` beside the workspace database, so
"refresh" can fetch the same tab again.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from src.bi_agent.datasets import MAX_UPLOAD_BYTES, DatasetError

FETCH_TIMEOUT_SECONDS = 20
_SHEET_PATH_RE = re.compile(r"^/spreadsheets/d/([A-Za-z0-9_-]{20,100})(?:/|$)")
_GID_RE = re.compile(r"(?:^|[#&?])gid=(\d{1,15})(?:$|&)")
_ALLOWED_REDIRECT_HOSTS = ("docs.google.com",)
_ALLOWED_REDIRECT_SUFFIXES = (".googleusercontent.com",)


def parse_sheet_link(link: str) -> Tuple[str, str]:
    """Return (sheet_id, gid) from a Google Sheets link, or raise DatasetError."""
    try:
        parsed = urllib.parse.urlsplit((link or "").strip())
    except ValueError:
        raise DatasetError("That doesn't look like a Google Sheets link.", 422)
    if parsed.scheme != "https" or parsed.hostname != "docs.google.com" or parsed.port not in (None, 443):
        raise DatasetError("Paste a link that starts with https://docs.google.com/spreadsheets/.", 422)
    if parsed.username or parsed.password:
        raise DatasetError("That doesn't look like a Google Sheets link.", 422)
    m = _SHEET_PATH_RE.match(parsed.path)
    if not m:
        raise DatasetError("Paste a link that starts with https://docs.google.com/spreadsheets/d/.", 422)
    gid_match = _GID_RE.search(parsed.fragment) or _GID_RE.search(parsed.query)
    return m.group(1), gid_match.group(1) if gid_match else "0"


def export_url(sheet_id: str, gid: str) -> str:
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}"


def _host_allowed(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.port not in (None, 443):
        return False
    return host in _ALLOWED_REDIRECT_HOSTS or any(host.endswith(s) for s in _ALLOWED_REDIRECT_SUFFIXES)


class _GoogleOnlyRedirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        if not _host_allowed(newurl):
            raise DatasetError("Google sent the download somewhere unexpected, so it was stopped.", 502)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener() -> urllib.request.OpenerDirector:
    # No proxy handler from the environment beyond the default, no file:// or ftp handlers.
    return urllib.request.build_opener(_GoogleOnlyRedirects())


def download_sheet_csv(sheet_id: str, gid: str, opener_factory: Callable[[], Any] = _opener) -> bytes:
    url = export_url(sheet_id, gid)
    request = urllib.request.Request(url, headers={"User-Agent": "bi-operations-agent/1.0"})
    try:
        with opener_factory().open(request, timeout=FETCH_TIMEOUT_SECONDS) as resp:
            final_url = resp.geturl()
            if not _host_allowed(final_url):
                raise DatasetError("Google sent the download somewhere unexpected, so it was stopped.", 502)
            content_type = (resp.headers.get("Content-Type") or "").lower()
            if "text/csv" not in content_type:
                # A private sheet answers with Google's sign-in page (HTML), not CSV.
                raise DatasetError(
                    "Google didn't return the sheet. Share it as \"Anyone with the link can view\" and try again.",
                    422,
                )
            body = resp.read(MAX_UPLOAD_BYTES + 1)
    except DatasetError:
        raise
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 404):
            raise DatasetError(
                "Google wouldn't share that sheet. Check the link and share it as \"Anyone with the link can view\".",
                422,
            )
        raise DatasetError(f"Google answered with an error ({exc.code}). Try again later.", 502)
    except (urllib.error.URLError, TimeoutError, OSError):
        raise DatasetError("Couldn't reach Google Sheets. Try again later.", 502)
    if len(body) > MAX_UPLOAD_BYTES:
        raise DatasetError("That sheet is larger than 20 MB.", 413)
    return body


# ---- where datasets came from -----------------------------------------------------------
def sources_path(data_dir: Path) -> Path:
    return data_dir / "sources.json"


def load_sources(data_dir: Path) -> Dict[str, Any]:
    path = sources_path(data_dir)
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _save_sources(data_dir: Path, sources: Dict[str, Any]) -> None:
    path = sources_path(data_dir)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(sources, indent=2), encoding="utf-8")
    tmp.replace(path)


def record_source(data_dir: Path, table: str, source: Optional[Dict[str, Any]]) -> None:
    sources = load_sources(data_dir)
    if source is None:
        sources.pop(table, None)
    else:
        previous = sources.get(table, {})
        source = {**source, "refreshed_at": time.time()}
        source.setdefault("added_at", previous.get("added_at", source["refreshed_at"]))
        sources[table] = source
    _save_sources(data_dir, sources)
