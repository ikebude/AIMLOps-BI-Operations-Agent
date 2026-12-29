"""Testers can say what went wrong, and anyone can delete their account and data for good."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.bi_agent.api import app
from src.bi_agent.workspaces import workspace_data_dir

PASSWORD = "correct horse battery"


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("BI_AGENT_CONTROL_DB", str(tmp_path / "control.db"))
    monkeypatch.setenv("BI_AGENT_WORKSPACE_DIR", str(tmp_path / "workspaces"))
    monkeypatch.setenv("BI_AGENT_ADMIN_EMAILS", "admin@b.co")
    return TestClient(app)


def _signup(client: TestClient, email: str) -> tuple[dict, str]:
    r = client.post("/v1/auth/signup", json={"email": email, "password": PASSWORD, "workspace_name": "Shop"})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}, r.json()["workspace"]["id"]


def test_feedback_reaches_the_admin_and_can_be_closed(client: TestClient) -> None:
    ada, ws = _signup(client, "ada@b.co")
    admin, _ = _signup(client, "admin@b.co")
    sent = {"kind": "confusing", "message": "I could not find where to upload.", "page": "/ask", "workspace_id": ws}
    assert client.post("/v1/feedback", json=sent, headers=ada).status_code == 201
    mark = {"kind": "wrong", "question": "Sales by branch", "page": "/ask", "workspace_id": ws}
    assert client.post("/v1/feedback", json=mark, headers=ada).status_code == 201

    assert client.get("/v1/admin/feedback", headers=ada).status_code == 403
    items = client.get("/v1/admin/feedback", headers=admin).json()["feedback"]
    assert [i["kind"] for i in items] == ["wrong", "confusing"]
    assert items[1]["email"] == "ada@b.co" and items[1]["workspace"] == "Shop"

    assert client.post(f"/v1/admin/feedback/{items[0]['id']}", json={"done": True}, headers=admin).status_code == 200
    items = client.get("/v1/admin/feedback", headers=admin).json()["feedback"]
    assert [i["kind"] for i in items] == ["confusing", "wrong"], "open items come first"


def test_feedback_needs_words_and_your_own_workspace(client: TestClient) -> None:
    ada, _ = _signup(client, "ada@b.co")
    _, other = _signup(client, "bola@b.co")
    assert client.post("/v1/feedback", json={"kind": "broken", "message": " "}, headers=ada).status_code == 422
    assert client.post("/v1/feedback", json={"kind": "rude", "message": "x"}, headers=ada).status_code == 422
    assert client.post("/v1/feedback", json={"kind": "idea", "message": "x", "workspace_id": other}, headers=ada).status_code == 404
    assert client.post("/v1/feedback", json={"kind": "idea", "message": "x"}).status_code == 401


def test_deleting_an_account_removes_its_data(client: TestClient, tmp_path: Path) -> None:
    ada, ws = _signup(client, "ada@b.co")
    client.post("/v1/feedback", json={"kind": "idea", "message": "x", "workspace_id": ws}, headers=ada)
    folder = workspace_data_dir(ws)
    assert (folder / "retail_ops.db").exists()

    assert client.post("/v1/me/delete", json={"password": "not my password", "confirm": "DELETE"}, headers=ada).status_code == 403
    assert folder.exists(), "a wrong password deletes nothing"

    r = client.post("/v1/me/delete", json={"password": PASSWORD, "confirm": "DELETE"}, headers=ada)
    assert r.status_code == 200 and r.json()["workspaces_deleted"] == 1
    assert not folder.exists()
    assert client.get("/v1/me", headers=ada).status_code == 401
    with sqlite3.connect(tmp_path / "control.db") as conn:
        for table in ("users", "workspaces", "memberships", "sessions", "feedback", "outbox"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table
        assert "ada@b.co" not in "\n".join(conn.iterdump())


def test_a_shared_workspace_is_not_deleted_under_other_people(client: TestClient) -> None:
    ada, ws = _signup(client, "ada@b.co")
    bola, _ = _signup(client, "bola@b.co")
    client.post(f"/v1/workspaces/{ws}/members", json={"email": "bola@b.co", "role": "analyst"}, headers=ada)
    r = client.post("/v1/me/delete", json={"password": PASSWORD, "confirm": "DELETE"}, headers=ada)
    assert r.status_code == 409 and "Shop" in r.json()["detail"]
    client.post(f"/v1/workspaces/{ws}/members", json={"email": "bola@b.co", "role": "owner"}, headers=ada)
    assert client.post("/v1/me/delete", json={"password": PASSWORD, "confirm": "DELETE"}, headers=ada).status_code == 200
    assert ws in [w["id"] for w in client.get("/v1/me", headers=bola).json()["workspaces"]]


def test_weekly_notes_read_like_a_person_wrote_them() -> None:
    from src.bi_agent.own_monitor import _day, _label

    assert _label({"label": "amount ngn"}, "amount_ngn") == "amount"
    assert _label({"label": "qty"}, "qty") == "quantity"
    assert _day("2026-12-28") == "28 Dec"
