"""Browser test of the web app: sign up, upload data, confirm meanings, ask, see a chart.

Runs only where Playwright and its Chromium are installed (the "browser" CI job).
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[2]
CSV = (
    "Sale Date,Branch,Product,Qty,Amount (NGN)\n"
    "03/01/2025,Ikeja,Garri,2,\"4,000\"\n"
    "15/01/2025,Lekki,Rice 50kg,1,\"85,000\"\n"
    "20/02/2025,Ikeja,Rice 50kg,2,\"170,000\"\n"
    "02/03/2025,Lekki,Garri,5,\"10,000\"\n"
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory):
    tmp = tmp_path_factory.mktemp("e2e")
    port = _free_port()
    env = {
        **os.environ,
        "BI_AGENT_CONTROL_DB": str(tmp / "control.db"),
        "BI_AGENT_WORKSPACE_DIR": str(tmp / "workspaces"),
        "BI_AGENT_ADMIN_EMAILS": "ada@example.com",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "src.bi_agent.api:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(120):
        try:
            urllib.request.urlopen(base + "/health", timeout=1)
            break
        except OSError:
            time.sleep(0.5)
    else:
        proc.terminate()
        pytest.fail("server did not start")
    yield base, tmp
    proc.terminate()
    proc.wait(timeout=10)


def test_sign_up_upload_confirm_ask(server) -> None:
    base, tmp = server
    csv_path = tmp / "sales.csv"
    csv_path.write_text(CSV, encoding="utf-8")
    errors: list[str] = []
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        page.on("console", lambda m: print(f"[console {m.type}] {m.text}"))
        page.on("requestfailed", lambda r: errors.append(f"request failed: {r.url} {r.failure}"))
        page.on("response", lambda r: print(f"[{r.status}] {r.url} {r.headers.get('content-type')}"))
        page.goto(base + "/app/#/signup")
        try:
            page.wait_for_selector("#company", timeout=15000)
        except Exception:
            print(page.content())
            raise AssertionError(f"sign-up form never appeared; page errors: {errors}")
        page.fill("#company", "Ada Stores")
        page.fill("#email", "ada@example.com")
        page.fill("#password", "correct horse battery")
        page.click("button[type=submit]")
        page.wait_for_url("**#/data")

        page.fill("#dsname", "sales")
        page.set_input_files("#file", str(csv_path))
        page.wait_for_url("**#/definitions")
        page.get_by_text("Draft, not used yet").wait_for()

        synonyms = page.locator("input[aria-label='Other words people use']").nth(1)
        synonyms.fill("sales, revenue")
        page.get_by_role("button", name="Confirm and use these").click()
        page.wait_for_url("**#/ask")

        page.fill("#q", "Total sales by branch")
        page.get_by_role("button", name="Ask", exact=True).click()
        page.locator("svg.chart").wait_for()
        assert page.locator("table td", has_text="Lekki").count() == 1

        page.goto(base + "/app/#/week")
        page.get_by_role("heading", name="Unusual days").wait_for()

        page.goto(base + "/app/#/billing")
        page.get_by_role("heading", name="Plan and billing").wait_for()
        page.get_by_role("progressbar", name="Questions asked").wait_for()

        page.goto(base + "/app/#/admin")
        page.get_by_text("Workspaces").first.wait_for()
        page.get_by_role("heading", name="Emails").wait_for()
        browser.close()
    assert errors == []


def test_forgot_password_link_from_email(server) -> None:
    import json
    import re
    import sqlite3

    base, tmp = server
    req = urllib.request.Request(
        base + "/v1/auth/signup",
        data=json.dumps({"email": "bola@example.com", "password": "correct horse battery", "workspace_name": "Bola"}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    urllib.request.urlopen(req, timeout=10)
    errors: list[str] = []
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        page.goto(base + "/app/#/signin")
        page.get_by_role("link", name="Forgot your password?").click()
        page.get_by_role("heading", name="Reset your password").wait_for()  # the sign-in page also has #email
        page.fill("#email", "bola@example.com")
        page.get_by_role("button", name="Send reset link").click()
        try:
            page.get_by_text("a link to reset the password is on its way").wait_for(timeout=15000)
        except Exception:
            print(page.url)
            print(page.inner_text("body"))
            raise AssertionError(f"no confirmation shown; page errors: {errors}")

        with sqlite3.connect(tmp / "control.db") as conn:
            body = conn.execute(
                "SELECT body FROM outbox WHERE to_email = ? AND subject LIKE 'Reset%' ORDER BY id DESC",
                ("bola@example.com",),
            ).fetchone()[0]
        token = re.search(r"#reset=([A-Za-z0-9_\-]+)", body).group(1)

        page.goto(base + f"/app/#reset={token}")
        page.wait_for_url("**#/reset")
        assert token not in page.url  # the token leaves the address bar straight away
        page.fill("#password", "a brand new passphrase")
        page.get_by_role("button", name="Save new password").click()
        page.get_by_text("Your password is changed").wait_for()

        page.goto(base + "/app/#/signin")
        page.get_by_role("heading", name="Sign in").wait_for()
        page.fill("#email", "bola@example.com")
        page.fill("#password", "a brand new passphrase")
        page.click("button[type=submit]")
        page.wait_for_url("**#/ask")
        page.get_by_role("link", name="Your account").click()
        page.get_by_text("Confirmed").wait_for()  # following the reset link proved the inbox is theirs
        browser.close()
    assert errors == []
