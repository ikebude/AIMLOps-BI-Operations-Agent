"""The web app is served by the API with strict security headers and no unsafe HTML sinks."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from src.bi_agent.api import APP_CSP, WEB_DIR, app

client = TestClient(app)


def test_root_redirects_to_the_app() -> None:
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/app/"


def test_app_shell_and_assets_are_served_with_csp() -> None:
    r = client.get("/app/")
    assert r.status_code == 200 and "BI Operations Agent" in r.text
    assert r.headers["content-security-policy"] == APP_CSP
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"
    for asset in ("app.js", "dom.js", "api.js", "chart.js", "styles.css", "favicon.svg"):
        assert client.get(f"/app/{asset}").status_code == 200, asset


def test_csp_forbids_inline_and_outside_code() -> None:
    assert "script-src 'self'" in APP_CSP and "unsafe-inline" not in APP_CSP and "unsafe-eval" not in APP_CSP
    assert "frame-ancestors 'none'" in APP_CSP


def test_pages_have_no_inline_script_style_or_outside_assets() -> None:
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html), "inline <script> would break the CSP"
    assert "<style" not in html and " style=" not in html
    assert not re.search(r"(src|href)=\"https?://", html), "assets must be served from this server"


def test_scripts_never_write_html_or_eval() -> None:
    for path in Path(WEB_DIR).glob("*.js"):
        code = path.read_text(encoding="utf-8")
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            assert sink not in code, f"{path.name} uses {sink}"
        assert "style:" not in code, f"{path.name} sets inline styles, which the CSP blocks"


def test_api_responses_are_not_cached(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("BI_AGENT_CONTROL_DB", str(tmp_path / "control.db"))
    monkeypatch.setenv("BI_AGENT_WORKSPACE_DIR", str(tmp_path / "workspaces"))
    r = client.post("/v1/auth/login", json={"email": "nobody@example.com", "password": "wrong password!!"})
    assert r.headers["cache-control"] == "no-store"


def test_scripts_parse_as_modules(tmp_path) -> None:
    """Catch syntax errors before a browser does (skipped where Node isn't installed)."""
    import shutil
    import subprocess

    import pytest

    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    for path in Path(WEB_DIR).glob("*.js"):
        copy = tmp_path / (path.stem + ".mjs")
        copy.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        result = subprocess.run([node, "--check", str(copy)], capture_output=True, text=True)
        assert result.returncode == 0, f"{path.name}: {result.stderr}"
