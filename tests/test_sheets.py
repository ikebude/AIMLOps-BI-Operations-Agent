"""Google Sheets import: link checks, Google-only downloads, refresh keeping confirmed meanings."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.bi_agent import sheets
from src.bi_agent.api import app
from src.bi_agent.datasets import DatasetError

SHEET_ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz012345"
LINK = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit#gid=77"
PASSWORD = "correct horse battery"

CSV_V1 = b"Date,Branch,Amount\n2025-01-05,Ikeja,1000\n2025-01-20,Lekki,3000\n"
CSV_V2 = b"Date,Branch,Amount\n2025-01-05,Ikeja,1000\n2025-01-20,Lekki,3000\n2025-02-02,Ajah,500\n"
CSV_CHANGED = b"Day,Shop,Total\n2025-01-05,Ikeja,1000\n"


# ---- links and downloads ----------------------------------------------------------------
def test_link_gives_sheet_and_tab() -> None:
    assert sheets.parse_sheet_link(LINK) == (SHEET_ID, "77")
    assert sheets.parse_sheet_link(f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit?usp=sharing") == (
        SHEET_ID,
        "0",
    )


@pytest.mark.parametrize(
    "link",
    [
        f"http://docs.google.com/spreadsheets/d/{SHEET_ID}",
        f"https://docs.google.com.evil.example/spreadsheets/d/{SHEET_ID}",
        f"https://user@docs.google.com/spreadsheets/d/{SHEET_ID}",
        f"https://docs.google.com:8443/spreadsheets/d/{SHEET_ID}",
        f"https://docs.google.com/document/d/{SHEET_ID}",
        "https://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
        "",
    ],
)
def test_other_links_are_refused(link: str) -> None:
    with pytest.raises(DatasetError) as err:
        sheets.parse_sheet_link(link)
    assert err.value.status == 422


@pytest.mark.parametrize(
    "url,allowed",
    [
        ("https://doc-0c-sheets.googleusercontent.com/export/abc", True),
        ("https://docs.google.com/spreadsheets/d/x/export", True),
        ("http://doc-0c-sheets.googleusercontent.com/export/abc", False),
        ("https://googleusercontent.com.evil.example/", False),
        ("https://127.0.0.1/", False),
    ],
)
def test_only_google_download_hosts(url: str, allowed: bool) -> None:
    assert sheets._host_allowed(url) is allowed


class _Resp:
    def __init__(self, body: bytes, content_type: str, url: str) -> None:
        self.body, self.headers, self.url = body, {"Content-Type": content_type}, url

    def __enter__(self) -> "_Resp":
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def geturl(self) -> str:
        return self.url

    def read(self, n: int) -> bytes:
        return self.body[:n]


class _Opener:
    def __init__(self, resp: _Resp) -> None:
        self.resp = resp
        self.requested: list[str] = []

    def open(self, request, timeout: float) -> _Resp:  # noqa: ANN001
        self.requested.append(request.full_url)
        return self.resp


def test_download_builds_its_own_export_address() -> None:
    opener = _Opener(_Resp(CSV_V1, "text/csv; charset=utf-8", "https://x.googleusercontent.com/e"))
    assert sheets.download_sheet_csv(SHEET_ID, "77", lambda: opener) == CSV_V1
    assert opener.requested == [f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=csv&gid=77"]


@pytest.mark.parametrize(
    "resp,status",
    [
        (_Resp(b"<html>sign in</html>", "text/html", "https://docs.google.com/x"), 422),
        (_Resp(b"a,b\n", "text/csv", "https://evil.example/x"), 502),
    ],
)
def test_private_or_redirected_sheets_are_refused(resp: _Resp, status: int) -> None:
    with pytest.raises(DatasetError) as err:
        sheets.download_sheet_csv(SHEET_ID, "0", lambda: _Opener(resp))
    assert err.value.status == status


def test_oversized_sheet_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sheets, "MAX_UPLOAD_BYTES", 10)
    resp = _Resp(b"x" * 50, "text/csv", "https://docs.google.com/x")
    with pytest.raises(DatasetError) as err:
        sheets.download_sheet_csv(SHEET_ID, "0", lambda: _Opener(resp))
    assert err.value.status == 413


def test_redirect_handler_blocks_other_hosts() -> None:
    handler = sheets._GoogleOnlyRedirects()
    with pytest.raises(DatasetError):
        handler.redirect_request(None, None, 302, "Found", {}, "https://evil.example/steal")


# ---- over HTTP ------------------------------------------------------------------------------
@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("BI_AGENT_CONTROL_DB", str(tmp_path / "control.db"))
    monkeypatch.setenv("BI_AGENT_WORKSPACE_DIR", str(tmp_path / "workspaces"))
    monkeypatch.delenv("BI_AGENT_API_KEY", raising=False)
    return TestClient(app)


def _signup(client: TestClient, email: str) -> tuple[str, str]:
    r = client.post("/v1/auth/signup", json={"email": email, "password": PASSWORD, "workspace_name": "Shop"})
    return r.json()["token"], r.json()["workspace"]["id"]


def _h(token: str, ws: str | None = None) -> dict:
    h = {"Authorization": f"Bearer {token}"}
    if ws:
        h["X-Workspace-Id"] = ws
    return h


def test_import_refresh_keeps_confirmed_meanings(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    served = {"csv": CSV_V1}
    calls: list[tuple[str, str]] = []

    def fake_download(sheet_id: str, gid: str) -> bytes:
        calls.append((sheet_id, gid))
        return served["csv"]

    monkeypatch.setattr(sheets, "download_sheet_csv", fake_download)
    token, ws = _signup(client, "ada@b.co")

    r = client.post(f"/v1/workspaces/{ws}/datasets/sales/google-sheet", json={"url": LINK}, headers=_h(token))
    assert r.status_code == 201, r.text
    assert calls == [(SHEET_ID, "77")]
    listed = {d["table"]: d for d in client.get(f"/v1/workspaces/{ws}/datasets", headers=_h(token)).json()["datasets"]}
    assert listed["sales"]["source"]["type"] == "google_sheet"
    assert listed["stores"]["source"]["type"] == "demo"

    assert client.post(f"/v1/workspaces/{ws}/definitions/confirm", headers=_h(token)).status_code == 200
    served["csv"] = CSV_V2
    refreshed = client.post(f"/v1/workspaces/{ws}/datasets/sales/refresh", headers=_h(token))
    assert refreshed.status_code == 200 and refreshed.json()["rows"] == 3
    defs = client.get(f"/v1/workspaces/{ws}/definitions", headers=_h(token)).json()
    assert defs["status"] == "confirmed"
    assert defs["tables"]["sales"]["latest_date"] == "2025-02-02"
    assert "Ajah" in defs["tables"]["sales"]["dimensions"]["branch"]["values"]

    ask = client.post("/v1/ask", json={"question": "amount by branch"}, headers=_h(token, ws))
    assert {row["branch"] for row in ask.json()["rows"]} == {"Ikeja", "Lekki", "Ajah"}

    # Columns changed: back to a draft for the owner to check.
    served["csv"] = CSV_CHANGED
    client.post(f"/v1/workspaces/{ws}/datasets/sales/refresh", headers=_h(token))
    assert client.get(f"/v1/workspaces/{ws}/definitions", headers=_h(token)).json()["status"] == "draft"


def test_refresh_needs_a_sheet_and_an_owner(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sheets, "download_sheet_csv", lambda sheet_id, gid: CSV_V1)
    owner, ws = _signup(client, "owner@b.co")
    analyst, _ = _signup(client, "analyst@b.co")
    client.post(f"/v1/workspaces/{ws}/members", json={"email": "analyst@b.co", "role": "analyst"}, headers=_h(owner))

    upload = client.put(
        f"/v1/workspaces/{ws}/datasets/uploaded", content=CSV_V1, headers={**_h(owner), "Content-Type": "text/csv"}
    )
    assert upload.status_code == 201
    assert client.post(f"/v1/workspaces/{ws}/datasets/uploaded/refresh", headers=_h(owner)).status_code == 409

    assert client.post(
        f"/v1/workspaces/{ws}/datasets/sales/google-sheet", json={"url": LINK}, headers=_h(analyst)
    ).status_code == 403
    assert client.post(
        f"/v1/workspaces/{ws}/datasets/sales/google-sheet",
        json={"url": "https://evil.example/spreadsheets/d/" + SHEET_ID},
        headers=_h(owner),
    ).status_code == 422
