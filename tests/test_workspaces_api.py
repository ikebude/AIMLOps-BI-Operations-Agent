"""Accounts and workspaces over HTTP: sign-up, sessions, isolation, roles, keys and admin."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.bi_agent.api import app
from src.bi_agent.workspaces import workspace_data_dir

PASSWORD = "correct horse battery"
QUESTION = "SELECT store_id FROM stores LIMIT 3"


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("BI_AGENT_CONTROL_DB", str(tmp_path / "control.db"))
    monkeypatch.setenv("BI_AGENT_WORKSPACE_DIR", str(tmp_path / "workspaces"))
    monkeypatch.setenv("BI_AGENT_ADMIN_EMAILS", "admin@b.co")
    monkeypatch.delenv("BI_AGENT_API_KEY", raising=False)
    return TestClient(app)


def _signup(client: TestClient, email: str, workspace: str = "Shop") -> dict:
    r = client.post(
        "/v1/auth/signup", json={"email": email, "password": PASSWORD, "workspace_name": workspace}
    )
    assert r.status_code == 201, r.text
    return r.json()


def _auth(token: str, workspace_id: str | None = None) -> dict:
    headers = {"Authorization": f"Bearer {token}"}
    if workspace_id:
        headers["X-Workspace-Id"] = workspace_id
    return headers


def test_signup_login_me_logout(client: TestClient) -> None:
    body = _signup(client, "ada@b.co")
    assert body["workspace"]["role"] == "owner"
    me = client.get("/v1/me", headers=_auth(body["token"]))
    assert me.status_code == 200 and me.json()["user"]["email"] == "ada@b.co"

    bad = client.post("/v1/auth/login", json={"email": "ada@b.co", "password": "wrong password!!"})
    assert bad.status_code == 401
    good = client.post("/v1/auth/login", json={"email": "ada@b.co", "password": PASSWORD})
    assert good.status_code == 200
    assert good.json()["workspaces"][0]["id"] == body["workspace"]["id"]

    token = good.json()["token"]
    assert client.post("/v1/auth/logout", headers=_auth(token)).status_code == 204
    assert client.get("/v1/me", headers=_auth(token)).status_code == 401


def test_signup_can_be_closed(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BI_AGENT_ALLOW_SIGNUP", "0")
    r = client.post(
        "/v1/auth/signup", json={"email": "a@b.co", "password": PASSWORD, "workspace_name": "Shop"}
    )
    assert r.status_code == 403


def test_member_asks_own_workspace_only(client: TestClient) -> None:
    ada = _signup(client, "ada@b.co", "Ada Shops")
    bola = _signup(client, "bola@b.co", "Bola Stores")
    ada_ws, bola_ws = ada["workspace"]["id"], bola["workspace"]["id"]

    r = client.post("/v1/ask", json={"question": QUESTION}, headers=_auth(ada["token"], ada_ws))
    assert r.status_code == 200 and r.json()["status"] == "ok" and len(r.json()["rows"]) == 3

    # Another workspace's id answers exactly like a missing one.
    cross = client.post("/v1/ask", json={"question": QUESTION}, headers=_auth(ada["token"], bola_ws))
    missing = client.post(
        "/v1/ask", json={"question": QUESTION}, headers=_auth(ada["token"], "ws_" + "0" * 16)
    )
    assert cross.status_code == missing.status_code == 404
    assert cross.json() == missing.json()

    no_ws = client.post("/v1/ask", json={"question": QUESTION}, headers=_auth(ada["token"]))
    assert no_ws.status_code == 400


def test_each_workspace_has_its_own_data_file(client: TestClient) -> None:
    ada = _signup(client, "ada@b.co")
    bola = _signup(client, "bola@b.co")
    ada_db = workspace_data_dir(ada["workspace"]["id"]) / "retail_ops.db"
    bola_db = workspace_data_dir(bola["workspace"]["id"]) / "retail_ops.db"
    assert ada_db.exists() and bola_db.exists() and ada_db != bola_db

    # Change Ada's copy; Bola's answers must not change.
    with sqlite3.connect(ada_db) as conn:
        conn.execute("DELETE FROM stores")
    ada_rows = client.post(
        "/v1/ask", json={"question": QUESTION}, headers=_auth(ada["token"], ada["workspace"]["id"])
    ).json()["rows"]
    bola_rows = client.post(
        "/v1/ask", json={"question": QUESTION}, headers=_auth(bola["token"], bola["workspace"]["id"])
    ).json()["rows"]
    assert ada_rows == [] and len(bola_rows) == 3


def test_owner_manages_members_analyst_cannot(client: TestClient) -> None:
    owner = _signup(client, "owner@b.co")
    analyst = _signup(client, "analyst@b.co", "Own")
    ws = owner["workspace"]["id"]

    added = client.post(
        f"/v1/workspaces/{ws}/members",
        json={"email": "analyst@b.co", "role": "analyst"},
        headers=_auth(owner["token"]),
    )
    assert added.status_code == 201

    # The analyst can ask questions in the shared workspace...
    r = client.post("/v1/ask", json={"question": QUESTION}, headers=_auth(analyst["token"], ws))
    assert r.status_code == 200
    # ...but can't add members, create keys or read the audit log.
    assert client.post(
        f"/v1/workspaces/{ws}/members",
        json={"email": "analyst@b.co", "role": "owner"},
        headers=_auth(analyst["token"]),
    ).status_code == 403
    assert client.post(
        f"/v1/workspaces/{ws}/api-keys", json={"name": "x"}, headers=_auth(analyst["token"])
    ).status_code == 403
    assert client.get(f"/v1/workspaces/{ws}/audit", headers=_auth(analyst["token"])).status_code == 403

    members = client.get(f"/v1/workspaces/{ws}/members", headers=_auth(analyst["token"])).json()["members"]
    assert {m["email"] for m in members} == {"owner@b.co", "analyst@b.co"}

    analyst_id = next(m["id"] for m in members if m["email"] == "analyst@b.co")
    assert client.delete(
        f"/v1/workspaces/{ws}/members/{analyst_id}", headers=_auth(analyst["token"])
    ).status_code == 204
    assert client.post(
        "/v1/ask", json={"question": QUESTION}, headers=_auth(analyst["token"], ws)
    ).status_code == 404


def test_workspace_api_key_reads_only_its_workspace(client: TestClient) -> None:
    owner = _signup(client, "owner@b.co")
    ws = owner["workspace"]["id"]
    created = client.post(
        f"/v1/workspaces/{ws}/api-keys", json={"name": "Reporting"}, headers=_auth(owner["token"])
    )
    assert created.status_code == 201
    key = created.json()["key"]

    r = client.post("/v1/ask", json={"question": QUESTION}, headers={"X-API-Key": key})
    assert r.status_code == 200 and len(r.json()["rows"]) == 3
    assert client.get("/v1/digest/weekly", headers={"X-API-Key": key}).status_code == 200

    listed = client.get(f"/v1/workspaces/{ws}/api-keys", headers=_auth(owner["token"])).json()["api_keys"]
    assert "key" not in listed[0]

    assert client.delete(
        f"/v1/workspaces/{ws}/api-keys/{created.json()['id']}", headers=_auth(owner["token"])
    ).status_code == 204
    assert client.post("/v1/ask", json={"question": QUESTION}, headers={"X-API-Key": key}).status_code == 401


def test_admin_console_and_suspension(client: TestClient) -> None:
    admin = _signup(client, "admin@b.co", "Platform")
    customer = _signup(client, "cust@b.co", "Customer")
    cust_ws = customer["workspace"]["id"]

    assert client.get("/v1/admin/workspaces", headers=_auth(customer["token"])).status_code == 403
    listing = client.get("/v1/admin/workspaces", headers=_auth(admin["token"]))
    assert listing.status_code == 200
    assert {w["id"] for w in listing.json()["workspaces"]} >= {cust_ws}
    users = client.get("/v1/admin/users", headers=_auth(admin["token"])).json()["users"]
    assert {u["email"] for u in users} == {"admin@b.co", "cust@b.co"}

    r = client.post(
        f"/v1/admin/workspaces/{cust_ws}/suspend", json={"suspended": True}, headers=_auth(admin["token"])
    )
    assert r.status_code == 200
    blocked = client.post("/v1/ask", json={"question": QUESTION}, headers=_auth(customer["token"], cust_ws))
    assert blocked.status_code == 403
    actions = [e["action"] for e in client.get("/v1/admin/audit", headers=_auth(admin["token"])).json()["entries"]]
    assert "workspace.suspend" in actions


def test_garbage_bearer_and_unknown_api_key_are_401(client: TestClient) -> None:
    assert client.get("/v1/me", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/v1/me").status_code == 401
    r = client.post("/v1/ask", json={"question": QUESTION}, headers={"X-API-Key": "bia_unknown"})
    assert r.status_code == 401


def test_legacy_key_still_reads_demo_data(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BI_AGENT_API_KEY", "legacy-key")
    r = client.post("/v1/ask", json={"question": QUESTION}, headers={"X-API-Key": "legacy-key"})
    assert r.status_code == 200 and len(r.json()["rows"]) == 3
