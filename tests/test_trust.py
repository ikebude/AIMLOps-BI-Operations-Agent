"""What customers check before trusting a service: legal pages, sign-ins, leaving and taking their data."""

from __future__ import annotations

import io
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.bi_agent import accounts
from src.bi_agent.api import app
from src.bi_agent.workspaces import get_control_plane, workspace_data_dir

PASSWORD = "correct horse battery"
CSV = b"Date,Branch,Receipt No,Amount\n2025-01-03,Lekki,R1,15000\n2025-01-04,Ikeja,R2,=1+1\n"


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("BI_AGENT_CONTROL_DB", str(tmp_path / "control.db"))
    monkeypatch.setenv("BI_AGENT_WORKSPACE_DIR", str(tmp_path / "workspaces"))
    for name in ("BI_AGENT_API_KEY", "BI_AGENT_SMTP_HOST", "BI_AGENT_LEGAL_NAME", "BI_AGENT_LEGAL_REVIEWED"):
        monkeypatch.delenv(name, raising=False)
    return TestClient(app)


def _signup(client: TestClient, email: str = "ada@b.co", ws: str = "Ada Stores") -> tuple[str, str]:
    r = client.post("/v1/auth/signup", json={"email": email, "password": PASSWORD, "workspace_name": ws})
    assert r.status_code == 201, r.text
    return r.json()["token"], r.json()["workspace"]["id"]


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_legal_pages_fill_in_from_settings_and_say_draft(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BI_AGENT_LEGAL_NAME", "Example Ventures")
    for page in ("terms", "privacy", "refunds"):
        r = client.get(f"/legal/{page}")
        assert r.status_code == 200 and "Example Ventures" in r.text and "Draft" in r.text
    assert "Nigeria Data Protection" in client.get("/legal/privacy").text
    monkeypatch.setenv("BI_AGENT_LEGAL_REVIEWED", "1")
    assert "Draft" not in client.get("/legal/terms").text
    assert client.get("/legal/nope").status_code == 404
    sec = client.get("/.well-known/security.txt").text
    assert sec.startswith("Contact: mailto:") and "Expires:" in sec


def test_every_response_carries_a_request_id_and_the_audit_log_records_where(client: TestClient) -> None:
    r = client.post("/v1/auth/signup", json={"email": "ada@b.co", "password": PASSWORD, "workspace_name": "Ada Stores"},
                    headers={"User-Agent": "TestBrowser/1.0", "X-Request-Id": "abcd1234efgh"})
    assert r.headers["X-Request-Id"] == "abcd1234efgh"
    assert len(client.get("/health").headers["X-Request-Id"]) == 16
    token, ws = r.json()["token"], r.json()["workspace"]["id"]
    entry = get_control_plane().audit_entries(workspace_id=ws)[0]
    assert entry["user_agent"] == "TestBrowser/1.0" and entry["request_id"] == "abcd1234efgh" and entry["ip"]
    csv_text = client.get(f"/v1/workspaces/{ws}/audit?format=csv", headers=_h(token)).text
    assert csv_text.startswith("time_utc,user_id,action") and "TestBrowser/1.0" in csv_text


def test_common_passwords_and_your_own_name_are_refused(client: TestClient) -> None:
    for pw in ("password123", "nigeria1234", "aaaaaaaaaaaa", "adaobi-is-great-2025"):
        r = client.post("/v1/auth/signup", json={"email": "adaobi@b.co", "password": pw, "workspace_name": "Shop"})
        assert r.status_code == 422, pw


def test_see_and_end_other_sign_ins(client: TestClient) -> None:
    token, _ = _signup(client)
    other = client.post("/v1/auth/login", json={"email": "ada@b.co", "password": PASSWORD}).json()["token"]
    sessions = client.get("/v1/me/sessions", headers=_h(token)).json()["sessions"]
    assert len(sessions) == 2 and sum(s["current"] for s in sessions) == 1
    target = next(s for s in sessions if not s["current"])
    assert client.delete(f"/v1/me/sessions/{target['id']}", headers=_h(token)).status_code == 204
    assert client.get("/v1/me", headers=_h(other)).status_code == 401
    third = client.post("/v1/auth/login", json={"email": "ada@b.co", "password": PASSWORD}).json()["token"]
    assert client.post("/v1/me/sessions/end-others", headers=_h(token)).json()["ended"] == 1
    assert client.get("/v1/me", headers=_h(third)).status_code == 401
    assert client.get("/v1/me", headers=_h(token)).status_code == 200


def test_an_unused_sign_in_ends_after_the_idle_time(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    token, _ = _signup(client)
    with get_control_plane()._conn() as conn:
        conn.execute("UPDATE sessions SET last_seen_at = ?", (time.time() - accounts.SESSION_IDLE_SECONDS - 5,))
    assert client.get("/v1/me", headers=_h(token)).status_code == 401


def test_api_keys_show_when_they_were_last_used(client: TestClient) -> None:
    token, ws = _signup(client)
    key = client.post(f"/v1/workspaces/{ws}/api-keys", json={"name": "Script"}, headers=_h(token)).json()["key"]
    assert client.get(f"/v1/workspaces/{ws}/api-keys", headers=_h(token)).json()["api_keys"][0]["last_used_at"] is None
    client.post("/v1/ask", json={"question": "total revenue in 2025"}, headers={"X-API-Key": key})
    assert client.get(f"/v1/workspaces/{ws}/api-keys", headers=_h(token)).json()["api_keys"][0]["last_used_at"]


def test_owner_downloads_everything_as_a_zip(client: TestClient) -> None:
    token, ws = _signup(client)
    client.put(f"/v1/workspaces/{ws}/datasets/sales", content=CSV, headers={**_h(token), "Content-Type": "text/csv"})
    r = client.get(f"/v1/workspaces/{ws}/export", headers=_h(token))
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(zf.namelist())
    assert {"tables/sales.csv", "column_meanings.json", "workspace.json", "closed_days.json"} <= names
    assert not any(n.startswith("tables/daily_sales") for n in names)  # demo data isn't theirs
    assert "'=1+1" in zf.read("tables/sales.csv").decode()  # a spreadsheet won't run it


def test_close_a_workspace_by_typing_its_name(client: TestClient) -> None:
    token, ws = _signup(client)
    assert client.post(f"/v1/workspaces/{ws}/close", json={"confirm_name": "Ada"}, headers=_h(token)).status_code == 422
    assert client.post(f"/v1/workspaces/{ws}/close", json={"confirm_name": "Ada Stores"}, headers=_h(token)).status_code == 200
    assert not workspace_data_dir(ws).exists() or not any(workspace_data_dir(ws).iterdir())
    assert all(w["id"] != ws for w in client.get("/v1/me", headers=_h(token)).json()["workspaces"])


def test_delete_account_needs_password_and_takes_solo_workspaces(client: TestClient) -> None:
    token, ws = _signup(client)
    assert client.post("/v1/me/delete", json={"password": PASSWORD, "confirm": "yes"}, headers=_h(token)).status_code == 422
    assert client.post("/v1/me/delete", json={"password": "wrong password!!", "confirm": "DELETE"}, headers=_h(token)).status_code == 403
    r = client.post("/v1/me/delete", json={"password": PASSWORD, "confirm": "DELETE"}, headers=_h(token))
    assert r.status_code == 200 and r.json()["workspaces_deleted"] == 1
    assert client.post("/v1/auth/login", json={"email": "ada@b.co", "password": PASSWORD}).status_code == 401


def test_sole_owner_of_a_shared_workspace_must_hand_it_over_first(client: TestClient) -> None:
    token, ws = _signup(client)
    _signup(client, "bola@b.co", "Bola")
    client.post(f"/v1/workspaces/{ws}/members", json={"email": "bola@b.co", "role": "analyst"}, headers=_h(token))
    r = client.post("/v1/me/delete", json={"password": PASSWORD, "confirm": "DELETE"}, headers=_h(token))
    assert r.status_code == 409 and "Ada Stores" in r.json()["detail"]
