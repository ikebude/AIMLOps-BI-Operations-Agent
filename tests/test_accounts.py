"""Control plane: passwords, sessions, roles, API keys, owners and the login throttle."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from src.bi_agent import accounts
from src.bi_agent.accounts import AccountError, ControlPlane, hash_password, verify_password

PASSWORD = "correct horse battery"


@pytest.fixture()
def control(tmp_path: Path) -> ControlPlane:
    provisioned: list[str] = []
    cp = ControlPlane(tmp_path / "control.db", provision_workspace=provisioned.append)
    cp.provisioned = provisioned  # type: ignore[attr-defined]
    return cp


def test_password_hash_is_salted_and_verifies() -> None:
    a, b = hash_password(PASSWORD), hash_password(PASSWORD)
    assert a != b and PASSWORD not in a
    assert verify_password(PASSWORD, a)
    assert not verify_password("wrong password!!", a)
    assert not verify_password(PASSWORD, "not-a-hash")


def test_signup_creates_owner_workspace_and_provisions_data(control: ControlPlane) -> None:
    user, ws = control.signup("Ada@Example.com ", PASSWORD, "  Ada's   Shops ")
    assert user.email == "ada@example.com"
    assert ws.name == "Ada's Shops"
    assert control.role_in(user, ws.id) == "owner"
    assert control.provisioned == [ws.id]  # type: ignore[attr-defined]
    with sqlite3.connect(control.db_path) as conn:
        stored = conn.execute("SELECT password_hash FROM users").fetchone()[0]
    assert stored.startswith("scrypt$") and PASSWORD not in stored


@pytest.mark.parametrize(
    "email,password,name,status",
    [
        ("not-an-email", PASSWORD, "Shop", 422),
        ("a@b.co", "short", "Shop", 422),
        ("a@b.co", PASSWORD, "   ", 422),
        ("a@b.co", PASSWORD, "x" * 200, 422),
    ],
)
def test_signup_validation(control: ControlPlane, email: str, password: str, name: str, status: int) -> None:
    with pytest.raises(AccountError) as err:
        control.signup(email, password, name)
    assert err.value.status == status


def test_duplicate_email_is_409(control: ControlPlane) -> None:
    control.signup("a@b.co", PASSWORD, "One")
    with pytest.raises(AccountError) as err:
        control.signup("A@B.CO", PASSWORD, "Two")
    assert err.value.status == 409


def test_login_and_session_round_trip(control: ControlPlane) -> None:
    user, _ = control.signup("a@b.co", PASSWORD, "Shop")
    assert control.authenticate("a@b.co", PASSWORD) == user
    token = control.create_session(user)
    assert control.user_for_session(token) == user
    with sqlite3.connect(control.db_path) as conn:
        hashes = [r[0] for r in conn.execute("SELECT token_hash FROM sessions")]
    assert token not in hashes
    control.revoke_session(token)
    assert control.user_for_session(token) is None
    assert control.user_for_session("") is None


def test_expired_session_is_rejected(control: ControlPlane, monkeypatch: pytest.MonkeyPatch) -> None:
    user, _ = control.signup("a@b.co", PASSWORD, "Shop")
    monkeypatch.setattr(accounts, "SESSION_TTL_SECONDS", -1)
    token = control.create_session(user)
    assert control.user_for_session(token) is None


def test_wrong_password_and_unknown_email_look_the_same(control: ControlPlane) -> None:
    control.signup("a@b.co", PASSWORD, "Shop")
    with pytest.raises(AccountError) as wrong:
        control.authenticate("a@b.co", "wrong password!!")
    with pytest.raises(AccountError) as unknown:
        control.authenticate("nobody@b.co", PASSWORD)
    assert wrong.value.status == unknown.value.status == 401
    assert wrong.value.message == unknown.value.message


def test_login_throttle_blocks_after_five_failures(control: ControlPlane) -> None:
    control.signup("a@b.co", PASSWORD, "Shop")
    for _ in range(accounts.LOGIN_MAX_FAILURES):
        with pytest.raises(AccountError):
            control.authenticate("a@b.co", "wrong password!!")
    with pytest.raises(AccountError) as err:
        control.authenticate("a@b.co", PASSWORD)
    assert err.value.status == 429


def test_admin_email_from_env(control: ControlPlane, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BI_AGENT_ADMIN_EMAILS", "boss@b.co")
    boss, _ = control.signup("boss@b.co", PASSWORD, "HQ")
    other, _ = control.signup("staff@b.co", PASSWORD, "Branch")
    assert boss.is_admin and not other.is_admin


def test_members_roles_and_last_owner(control: ControlPlane) -> None:
    owner, ws = control.signup("owner@b.co", PASSWORD, "Shop")
    analyst, _ = control.signup("analyst@b.co", PASSWORD, "Own")
    control.add_member(owner, ws.id, "analyst@b.co", "analyst")
    assert control.role_in(analyst, ws.id) == "analyst"
    with pytest.raises(AccountError) as err:
        control.add_member(owner, ws.id, "ghost@b.co", "analyst")
    assert err.value.status == 404
    with pytest.raises(AccountError):
        control.add_member(owner, ws.id, "analyst@b.co", "superuser")
    # The only owner can't demote or remove themselves.
    with pytest.raises(AccountError) as err:
        control.add_member(owner, ws.id, "owner@b.co", "analyst")
    assert err.value.status == 409
    with pytest.raises(AccountError):
        control.remove_member(owner, ws.id, owner.id)
    assert control.role_in(owner, ws.id) == "owner"
    control.remove_member(owner, ws.id, analyst.id)
    assert control.role_in(analyst, ws.id) is None


def test_api_keys_are_hashed_scoped_and_revocable(control: ControlPlane) -> None:
    owner, ws = control.signup("owner@b.co", PASSWORD, "Shop")
    _, other_ws = control.signup("x@b.co", PASSWORD, "Other")
    created = control.create_api_key(owner, ws.id, "Reporting")
    raw = created["key"]
    assert raw.startswith("bia_")
    assert control.workspace_for_api_key(raw) == ws.id
    assert control.workspace_for_api_key("bia_made-up") is None
    with sqlite3.connect(control.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM api_keys WHERE key_hash = ?", (raw,)).fetchone()[0] == 0
    listed = control.list_api_keys(ws.id)
    assert listed[0]["prefix"] == raw[:10] and "key" not in listed[0]
    with pytest.raises(AccountError):
        control.revoke_api_key(owner, other_ws.id, created["id"])
    control.revoke_api_key(owner, ws.id, created["id"])
    assert control.workspace_for_api_key(raw) is None


def test_suspend_and_audit(control: ControlPlane) -> None:
    owner, ws = control.signup("owner@b.co", PASSWORD, "Shop")
    control.set_suspended(owner, ws.id, True)
    assert control.get_workspace(ws.id).suspended  # type: ignore[union-attr]
    actions = [e["action"] for e in control.audit_entries(workspace_id=ws.id)]
    assert "workspace.suspend" in actions and "workspace.create" in actions


def test_workspace_ids_are_validated(control: ControlPlane) -> None:
    assert control.get_workspace("../../etc") is None
    assert control.get_workspace("ws_" + "0" * 16) is None
