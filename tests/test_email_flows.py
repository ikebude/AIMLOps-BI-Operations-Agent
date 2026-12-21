"""Stage 7a: email confirmation, password reset, password change, invitations and the outbox."""

from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.bi_agent import mail
from src.bi_agent.accounts import ControlPlane
from src.bi_agent.api import app
from src.bi_agent.workspaces import get_control_plane

PASSWORD = "correct horse battery"
NEW_PASSWORD = "a brand new passphrase"
QUESTION = {"question": "What was the total revenue in 2025?"}


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("BI_AGENT_CONTROL_DB", str(tmp_path / "control.db"))
    monkeypatch.setenv("BI_AGENT_WORKSPACE_DIR", str(tmp_path / "workspaces"))
    monkeypatch.setenv("BI_AGENT_ADMIN_EMAILS", "admin@b.co")
    monkeypatch.setenv("BI_AGENT_PUBLIC_URL", "https://bi.example.com")
    for name in ("BI_AGENT_SMTP_HOST", "BI_AGENT_SMTP_FROM", "BI_AGENT_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return TestClient(app)


def _signup(client: TestClient, email: str, workspace: str = "Shop") -> dict:
    r = client.post("/v1/auth/signup", json={"email": email, "password": PASSWORD, "workspace_name": workspace})
    assert r.status_code == 201, r.text
    return r.json()


def _auth(token: str, ws: str | None = None) -> dict:
    h = {"Authorization": f"Bearer {token}"}
    if ws:
        h["X-Workspace-Id"] = ws
    return h


def _emails(to: str) -> list[dict]:
    with get_control_plane()._conn() as conn:
        rows = conn.execute("SELECT * FROM outbox WHERE to_email = ? ORDER BY id", (to,)).fetchall()
    return [dict(r) for r in rows]


def _link_token(email: dict, kind: str) -> str:
    match = re.search(rf"https://bi\.example\.com/app/#{kind}=([A-Za-z0-9_\-]+)", email["body"])
    assert match, email["body"]
    return match.group(1)


# ---- Email confirmation --------------------------------------------------------------------


def test_signup_sends_a_confirmation_link_that_works_once(client: TestClient) -> None:
    body = _signup(client, "ada@b.co")
    assert body["user"]["email_verified"] is False
    [email] = _emails("ada@b.co")
    assert "Confirm" in email["subject"]
    token = _link_token(email, "verify")

    r = client.post("/v1/auth/verify-email/confirm", json={"token": token})
    assert r.status_code == 200
    assert client.get("/v1/me", headers=_auth(body["token"])).json()["user"]["email_verified"] is True
    again = client.post("/v1/auth/verify-email/confirm", json={"token": token})
    assert again.status_code == 400
    assert "expired or was already used" in again.json()["detail"]


def test_confirmation_can_be_sent_again(client: TestClient) -> None:
    body = _signup(client, "ada@b.co")
    r = client.post("/v1/auth/verify-email", headers=_auth(body["token"]))
    assert r.status_code == 202
    assert len(_emails("ada@b.co")) == 2
    assert client.post("/v1/auth/verify-email").status_code == 401


# ---- Password reset ------------------------------------------------------------------------


def test_reset_answers_the_same_for_unknown_emails(client: TestClient) -> None:
    _signup(client, "ada@b.co")
    known = client.post("/v1/auth/password-reset", json={"email": "ada@b.co"})
    unknown = client.post("/v1/auth/password-reset", json={"email": "nobody@b.co"})
    junk = client.post("/v1/auth/password-reset", json={"email": "not an email"})
    assert known.status_code == unknown.status_code == junk.status_code == 202
    assert known.json() == unknown.json() == junk.json()
    assert _emails("nobody@b.co") == []
    assert any("Reset" in e["subject"] for e in _emails("ada@b.co"))


def test_reset_changes_the_password_and_signs_out_everywhere(client: TestClient) -> None:
    old = _signup(client, "ada@b.co")
    client.post("/v1/auth/password-reset", json={"email": "ada@b.co"})
    token = _link_token(_emails("ada@b.co")[-1], "reset")

    short = client.post("/v1/auth/password-reset/confirm", json={"token": token, "password": "short"})
    assert short.status_code == 422
    ok = client.post("/v1/auth/password-reset/confirm", json={"token": token, "password": NEW_PASSWORD})
    assert ok.status_code == 200, ok.text

    assert client.get("/v1/me", headers=_auth(old["token"])).status_code == 401
    assert client.post("/v1/auth/login", json={"email": "ada@b.co", "password": PASSWORD}).status_code == 401
    login = client.post("/v1/auth/login", json={"email": "ada@b.co", "password": NEW_PASSWORD})
    assert login.status_code == 200
    assert login.json()["user"]["email_verified"] is True  # they proved they read that inbox
    assert "changed" in _emails("ada@b.co")[-1]["subject"]
    reuse = client.post("/v1/auth/password-reset/confirm", json={"token": token, "password": NEW_PASSWORD + "!"})
    assert reuse.status_code == 400


def test_only_the_newest_reset_link_works(client: TestClient) -> None:
    _signup(client, "ada@b.co")
    client.post("/v1/auth/password-reset", json={"email": "ada@b.co"})
    first = _link_token(_emails("ada@b.co")[-1], "reset")
    client.post("/v1/auth/password-reset", json={"email": "ada@b.co"})
    second = _link_token(_emails("ada@b.co")[-1], "reset")
    assert client.post("/v1/auth/password-reset/confirm", json={"token": first, "password": NEW_PASSWORD}).status_code == 400
    assert client.post("/v1/auth/password-reset/confirm", json={"token": second, "password": NEW_PASSWORD}).status_code == 200


def test_expired_reset_links_fail(client: TestClient) -> None:
    _signup(client, "ada@b.co")
    client.post("/v1/auth/password-reset", json={"email": "ada@b.co"})
    token = _link_token(_emails("ada@b.co")[-1], "reset")
    with get_control_plane()._conn() as conn:
        conn.execute("UPDATE one_time_tokens SET expires_at = ? WHERE purpose = 'reset'", (time.time() - 1,))
    r = client.post("/v1/auth/password-reset/confirm", json={"token": token, "password": NEW_PASSWORD})
    assert r.status_code == 400


def test_made_up_links_fail(client: TestClient) -> None:
    r = client.post("/v1/auth/password-reset/confirm", json={"token": "x" * 43, "password": NEW_PASSWORD})
    assert r.status_code == 400
    assert client.post("/v1/invites/accept", json={"token": "nope", "password": NEW_PASSWORD}).status_code == 400


# ---- Password change -----------------------------------------------------------------------


def test_change_password_keeps_this_session_and_ends_the_others(client: TestClient) -> None:
    first = _signup(client, "ada@b.co")
    other = client.post("/v1/auth/login", json={"email": "ada@b.co", "password": PASSWORD}).json()["token"]

    wrong = client.post(
        "/v1/me/password",
        json={"current_password": "not my password", "new_password": NEW_PASSWORD},
        headers=_auth(first["token"]),
    )
    assert wrong.status_code == 403
    ok = client.post(
        "/v1/me/password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=_auth(first["token"]),
    )
    assert ok.status_code == 200
    assert client.get("/v1/me", headers=_auth(first["token"])).status_code == 200
    assert client.get("/v1/me", headers=_auth(other)).status_code == 401
    assert "changed" in _emails("ada@b.co")[-1]["subject"]


# ---- Invitations ---------------------------------------------------------------------------


def test_inviting_someone_new_sends_a_link_that_creates_their_account(client: TestClient) -> None:
    owner = _signup(client, "owner@b.co", "Ada Stores")
    ws = owner["workspace"]["id"]
    r = client.post(
        f"/v1/workspaces/{ws}/members", json={"email": "New@B.co", "role": "analyst"}, headers=_auth(owner["token"])
    )
    assert r.status_code == 201
    assert r.json() == {"status": "invited", "email": "new@b.co", "role": "analyst"}
    [invite_mail] = _emails("new@b.co")
    assert "Ada Stores" in invite_mail["subject"] and "owner@b.co" in invite_mail["body"]

    pending = client.get(f"/v1/workspaces/{ws}/invites", headers=_auth(owner["token"])).json()["invites"]
    assert [p["email"] for p in pending] == ["new@b.co"]

    token = _link_token(invite_mail, "invite")
    no_pw = client.post("/v1/invites/accept", json={"token": token})
    assert no_pw.status_code == 422  # the link still works after this
    joined = client.post("/v1/invites/accept", json={"token": token, "password": NEW_PASSWORD})
    assert joined.status_code == 200, joined.text
    body = joined.json()
    assert body["new_account"] is True and body["workspace"]["name"] == "Ada Stores"
    assert body["user"]["email_verified"] is True

    asked = client.post("/v1/ask", json=QUESTION, headers=_auth(body["token"], ws))
    assert asked.status_code == 200
    members = client.get(f"/v1/workspaces/{ws}/members", headers=_auth(owner["token"])).json()["members"]
    assert {m["email"]: m["role"] for m in members}["new@b.co"] == "analyst"
    assert client.get(f"/v1/workspaces/{ws}/invites", headers=_auth(owner["token"])).json()["invites"] == []
    assert client.post("/v1/invites/accept", json={"token": token, "password": NEW_PASSWORD}).status_code == 400


def test_people_with_accounts_are_added_straight_away(client: TestClient) -> None:
    owner = _signup(client, "owner@b.co")
    _signup(client, "bola@b.co", "Bola")
    ws = owner["workspace"]["id"]
    r = client.post(
        f"/v1/workspaces/{ws}/members", json={"email": "bola@b.co", "role": "analyst"}, headers=_auth(owner["token"])
    )
    assert r.status_code == 201 and r.json()["status"] == "added"


def test_cancelled_invitations_stop_working(client: TestClient) -> None:
    owner = _signup(client, "owner@b.co")
    ws = owner["workspace"]["id"]
    client.post(f"/v1/workspaces/{ws}/members", json={"email": "new@b.co", "role": "owner"}, headers=_auth(owner["token"]))
    token = _link_token(_emails("new@b.co")[-1], "invite")
    [invite] = client.get(f"/v1/workspaces/{ws}/invites", headers=_auth(owner["token"])).json()["invites"]
    assert client.delete(f"/v1/workspaces/{ws}/invites/{invite['id']}", headers=_auth(owner["token"])).status_code == 204
    assert client.post("/v1/invites/accept", json={"token": token, "password": NEW_PASSWORD}).status_code == 400


def test_only_owners_invite_and_see_invitations(client: TestClient) -> None:
    owner = _signup(client, "owner@b.co")
    analyst = _signup(client, "analyst@b.co", "Own")
    ws = owner["workspace"]["id"]
    client.post(f"/v1/workspaces/{ws}/members", json={"email": "analyst@b.co", "role": "analyst"}, headers=_auth(owner["token"]))
    r = client.post(f"/v1/workspaces/{ws}/members", json={"email": "x@b.co", "role": "owner"}, headers=_auth(analyst["token"]))
    assert r.status_code == 403
    assert client.get(f"/v1/workspaces/{ws}/invites", headers=_auth(analyst["token"])).status_code == 403
    assert _emails("x@b.co") == []


# ---- Outbox and sending --------------------------------------------------------------------


def test_admin_outbox_never_shows_email_bodies(client: TestClient) -> None:
    admin = _signup(client, "admin@b.co", "Platform")
    _signup(client, "ada@b.co")
    r = client.get("/v1/admin/outbox", headers=_auth(admin["token"]))
    assert r.status_code == 200
    data = r.json()
    assert data["smtp_configured"] is False
    assert {e["to_email"] for e in data["emails"]} == {"admin@b.co", "ada@b.co"}
    assert all("body" not in e for e in data["emails"])
    assert "#verify=" not in r.text


def test_smtp_sending_clears_bodies_and_retries_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    control = ControlPlane(tmp_path / "control.db")
    monkeypatch.setenv("BI_AGENT_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("BI_AGENT_SMTP_FROM", "BI Agent <no-reply@example.com>")
    sent: list = []
    monkeypatch.setattr(mail, "_smtp_send", lambda msg: sent.append(msg))
    mail.enqueue(control, "ada@b.co", "Hello", "secret link", send_now=False)
    assert mail.send_pending(control) == 1
    assert sent[0]["To"] == "ada@b.co" and sent[0]["From"].endswith("<no-reply@example.com>")
    with control._conn() as conn:
        row = conn.execute("SELECT body, sent_at FROM outbox").fetchone()
    assert row["body"] == "" and row["sent_at"] is not None

    def boom(_msg):
        raise OSError("connection refused")

    monkeypatch.setattr(mail, "_smtp_send", boom)
    mail.enqueue(control, "bola@b.co", "Hi", "another link", send_now=False)
    for _ in range(mail.MAX_ATTEMPTS + 2):
        mail.send_pending(control)
    [failed] = [e for e in mail.outbox_status(control) if e["to_email"] == "bola@b.co"]
    assert failed["attempts"] == mail.MAX_ATTEMPTS and "connection refused" in failed["last_error"]
    assert failed["sent_at"] is None


def test_nothing_is_sent_without_smtp_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BI_AGENT_SMTP_HOST", raising=False)
    control = ControlPlane(tmp_path / "control.db")
    monkeypatch.setattr(mail, "_smtp_send", lambda msg: pytest.fail("should not send"))
    mail.enqueue(control, "ada@b.co", "Hello", "body")
    assert mail.send_pending(control) == 0


def test_older_control_databases_get_the_new_column(tmp_path: Path) -> None:
    path = tmp_path / "control.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE, "
            "password_hash TEXT NOT NULL, is_admin INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL)"
        )
    control = ControlPlane(path)
    user, _ = control.signup("ada@b.co", PASSWORD, "Shop")
    assert user.email_verified is False
