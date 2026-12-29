"""Accounts, workspaces, roles, sessions and API keys: the SaaS control plane.

Everything here lives in one SQLite file (``control.db``), kept apart from every
workspace's business data. Each workspace gets its own data file, so one customer's
questions can never read another customer's tables.

Security choices:
- Passwords are hashed with scrypt from the standard library (no extra dependency).
- Session tokens and API keys are random, shown once, and stored only as SHA-256 hashes.
- Login failures are throttled per email (in-process; move to Redis before running
  several API processes).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

from src.bi_agent import passwords, reqctx

ROLES = ("owner", "analyst")
SESSION_TTL_SECONDS = int(os.getenv("BI_AGENT_SESSION_TTL_SECONDS", str(7 * 24 * 3600)))
# A sign-in nobody has used for this long ends, even before its seven days are up.
SESSION_IDLE_SECONDS = int(os.getenv("BI_AGENT_SESSION_IDLE_SECONDS", str(60 * 60)))
API_KEY_PREFIX = "bia_"
MIN_PASSWORD_LEN = 10
MAX_PASSWORD_LEN = 256
MAX_NAME_LEN = 80
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 15 * 60
RESET_TTL_SECONDS = 60 * 60
VERIFY_TTL_SECONDS = 48 * 3600
INVITE_TTL_SECONDS = 7 * 24 * 3600
LINK_USED_OR_EXPIRED = "This link has expired or was already used. Ask for a new one."

_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,63}$")
_WORKSPACE_ID_RE = re.compile(r"^ws_[0-9a-f]{16}$")

# scrypt cost: n=2**14, r=8, p=1 uses about 16 MB per hash and ~50 ms on a small VM.
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    suspended INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS memberships (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('owner', 'analyst')),
    created_at REAL NOT NULL,
    PRIMARY KEY (user_id, workspace_id)
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at REAL NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS api_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    key_prefix TEXT NOT NULL,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at REAL NOT NULL,
    revoked_at REAL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    actor_user_id INTEGER,
    workspace_id TEXT,
    action TEXT NOT NULL,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS one_time_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,
    purpose TEXT NOT NULL CHECK (purpose IN ('verify', 'reset', 'invite')),
    user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    email TEXT,
    workspace_id TEXT REFERENCES workspaces(id) ON DELETE CASCADE,
    role TEXT,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    used_at REAL
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    to_email TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at REAL NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    sent_at REAL,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS subscriptions (
    workspace_id TEXT PRIMARY KEY REFERENCES workspaces(id) ON DELETE CASCADE,
    plan TEXT NOT NULL,
    current_period_end REAL,
    source TEXT,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS usage (
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    month TEXT NOT NULL,
    questions INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (workspace_id, month)
);
CREATE TABLE IF NOT EXISTS payments (
    reference TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    plan TEXT NOT NULL,
    amount_kobo INTEGER NOT NULL,
    status TEXT NOT NULL,
    detail TEXT,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at REAL NOT NULL,
    paid_at REAL
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    workspace_id TEXT REFERENCES workspaces(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    page TEXT,
    question TEXT,
    done_at REAL
);
CREATE INDEX IF NOT EXISTS idx_payments_ws ON payments(workspace_id, created_at);
-- One row per renewal reminder sent, so a restart never sends the same one twice.
CREATE TABLE IF NOT EXISTS reminders_sent (
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    period_end REAL NOT NULL,
    kind TEXT NOT NULL,
    sent_at REAL NOT NULL,
    PRIMARY KEY (workspace_id, period_end, kind)
);
CREATE INDEX IF NOT EXISTS idx_tokens_purpose ON one_time_tokens(purpose, workspace_id);
CREATE INDEX IF NOT EXISTS idx_outbox_pending ON outbox(sent_at);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_memberships_ws ON memberships(workspace_id);
CREATE INDEX IF NOT EXISTS idx_audit_ws ON audit_log(workspace_id, at);
"""


# "Right" and "wrong" are one-tap marks under an answer; the rest come from the feedback page.
FEEDBACK_KINDS = ("broken", "confusing", "idea", "other", "right", "wrong")


class AccountError(Exception):
    """A request the control plane refuses. ``status`` maps to an HTTP status code."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass(frozen=True)
class User:
    id: int
    email: str
    is_admin: bool
    email_verified: bool = False


@dataclass(frozen=True)
class Workspace:
    id: str
    name: str
    suspended: bool


def _sha256(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_hex, hash_hex = stored.split("$")
        if scheme != "scrypt":
            return False
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(hash_hex) // 2,
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), hash_hex)


# Used when an email is unknown, so a failed login takes as long as a wrong password.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def normalise_email(email: str) -> str:
    cleaned = (email or "").strip().lower()
    if not _EMAIL_RE.match(cleaned):
        raise AccountError("Enter a valid email address.", 422)
    return cleaned


def _check_password(password: str, email: Optional[str] = None, workspace: Optional[str] = None) -> None:
    if not isinstance(password, str) or not (MIN_PASSWORD_LEN <= len(password) <= MAX_PASSWORD_LEN):
        raise AccountError(
            f"Password must be {MIN_PASSWORD_LEN} to {MAX_PASSWORD_LEN} characters.", 422
        )
    reason = passwords.problem(password, email, workspace)
    if reason:
        raise AccountError(reason, 422)


def _clean_name(name: str, what: str) -> str:
    cleaned = " ".join((name or "").split())
    if not (1 <= len(cleaned) <= MAX_NAME_LEN):
        raise AccountError(f"{what} must be 1 to {MAX_NAME_LEN} characters.", 422)
    return cleaned


def is_valid_workspace_id(workspace_id: str) -> bool:
    return bool(_WORKSPACE_ID_RE.match(workspace_id or ""))


def _admin_emails() -> set[str]:
    raw = os.getenv("BI_AGENT_ADMIN_EMAILS", "")
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


class LoginThrottle:
    """Counts recent failed logins per email; blocks after LOGIN_MAX_FAILURES in the window."""

    def __init__(self) -> None:
        self._failures: Dict[str, List[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> List[float]:
        kept = [t for t in self._failures.get(key, []) if now - t < LOGIN_WINDOW_SECONDS]
        if kept:
            self._failures[key] = kept
        else:
            self._failures.pop(key, None)
        return kept

    def is_blocked(self, key: str) -> bool:
        with self._lock:
            return len(self._recent(key, time.time())) >= LOGIN_MAX_FAILURES

    def record_failure(self, key: str) -> None:
        with self._lock:
            now = time.time()
            self._recent(key, now)
            self._failures.setdefault(key, []).append(now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


class ControlPlane:
    """Users, workspaces, memberships, sessions, API keys and the audit log."""

    def __init__(
        self,
        db_path: Path,
        provision_workspace: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._provision = provision_workspace
        self.throttle = LoginThrottle()
        with self._conn() as conn:
            # The app and the jobs container share this file; WAL lets one read while the other writes.
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            # Added in stage 7; older control.db files get the column on first start.
            columns = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
            if "email_verified" not in columns:
                conn.execute("ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 0")
            if "weekly_digest" not in columns:
                conn.execute("ALTER TABLE users ADD COLUMN weekly_digest INTEGER NOT NULL DEFAULT 1")
            # Where each audit entry and session came from, and idle sign-out (Dec 2026).
            audit_cols = {r["name"] for r in conn.execute("PRAGMA table_info(audit_log)")}
            for col in ("ip", "user_agent", "request_id"):
                if col not in audit_cols:
                    conn.execute(f"ALTER TABLE audit_log ADD COLUMN {col} TEXT")
            session_cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)")}
            for col, kind in (("last_seen_at", "REAL"), ("ip", "TEXT"), ("user_agent", "TEXT")):
                if col not in session_cols:
                    conn.execute(f"ALTER TABLE sessions ADD COLUMN {col} {kind}")
            if "last_used_at" not in {r["name"] for r in conn.execute("PRAGMA table_info(api_keys)")}:
                conn.execute("ALTER TABLE api_keys ADD COLUMN last_used_at REAL")
            # Paying for 3 or 12 months at once (Dec 2026).
            if "months" not in {r["name"] for r in conn.execute("PRAGMA table_info(payments)")}:
                conn.execute("ALTER TABLE payments ADD COLUMN months INTEGER NOT NULL DEFAULT 1")

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ---- audit ---------------------------------------------------------------------------
    @staticmethod
    def _audit(
        conn: sqlite3.Connection,
        action: str,
        actor_user_id: Optional[int] = None,
        workspace_id: Optional[str] = None,
        detail: Optional[str] = None,
    ) -> None:
        meta = reqctx.get()
        conn.execute(
            "INSERT INTO audit_log (at, actor_user_id, workspace_id, action, detail, ip, user_agent, request_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (time.time(), actor_user_id, workspace_id, action, detail, meta.get("ip"), meta.get("user_agent"),
             meta.get("request_id")),
        )

    def log(self, actor: User, workspace_id: Optional[str], action: str, detail: Optional[str]) -> None:
        with self._conn() as conn:
            self._audit(conn, action, actor.id, workspace_id, detail)

    def audit_entries(self, workspace_id: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
        sql = "SELECT at, actor_user_id, workspace_id, action, detail, ip, user_agent, request_id FROM audit_log"
        params: tuple = ()
        if workspace_id:
            sql += " WHERE workspace_id = ?"
            params = (workspace_id,)
        sql += " ORDER BY id DESC LIMIT ?"
        with self._conn() as conn:
            return [dict(r) for r in conn.execute(sql, params + (int(limit),))]

    def forget_old_activity(self, now: Optional[float] = None) -> int:
        """Activity is kept for 12 months, as the privacy notice says."""
        with self._conn() as conn:
            return conn.execute("DELETE FROM audit_log WHERE at < ?", ((now or time.time()) - 365 * 86400,)).rowcount

    # ---- feedback ------------------------------------------------------------------------
    def add_feedback(
        self, user: User, workspace_id: Optional[str], kind: str, message: str, page: str = "", question: str = ""
    ) -> None:
        if kind not in FEEDBACK_KINDS:
            raise AccountError(f"Kind must be one of: {', '.join(FEEDBACK_KINDS)}.", 422)
        message = message.strip()[:4000]
        if not message and kind not in ("right", "wrong"):
            raise AccountError("Write a few words first.", 422)
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO feedback (at, user_id, workspace_id, kind, message, page, question) VALUES (?,?,?,?,?,?,?)",
                (time.time(), user.id, workspace_id, kind, message, page.strip()[:80], question.strip()[:2000]),
            )

    def list_feedback(self, limit: int = 200) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT f.id, f.at, f.kind, f.message, f.page, f.question, f.done_at, u.email, w.name AS workspace "
                "FROM feedback f LEFT JOIN users u ON u.id = f.user_id LEFT JOIN workspaces w ON w.id = f.workspace_id "
                "ORDER BY f.done_at IS NOT NULL, f.id DESC LIMIT ?",
                (int(limit),),
            )
            return [dict(r) for r in rows]

    def close_feedback(self, actor: User, feedback_id: int, done: bool) -> None:
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE feedback SET done_at = ? WHERE id = ?", (time.time() if done else None, int(feedback_id))
            )
            if cur.rowcount == 0:
                raise AccountError("That feedback is not here any more.", 404)

    # ---- users and sessions --------------------------------------------------------------
    def signup(self, email: str, password: str, workspace_name: str) -> tuple[User, Workspace]:
        email = normalise_email(email)
        _check_password(password, email, workspace_name)
        ws_name = _clean_name(workspace_name, "Workspace name")
        pw_hash = hash_password(password)
        is_admin = 1 if email in _admin_emails() else 0
        with self._conn() as conn:
            if conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
                raise AccountError("An account with this email already exists.", 409)
            cur = conn.execute(
                "INSERT INTO users (email, password_hash, is_admin, created_at) VALUES (?, ?, ?, ?)",
                (email, pw_hash, is_admin, time.time()),
            )
            user_id = int(cur.lastrowid)
            self._audit(conn, "user.signup", actor_user_id=user_id)
        user = User(id=user_id, email=email, is_admin=bool(is_admin))
        workspace = self.create_workspace(user, ws_name)
        return user, workspace

    def authenticate(self, email: str, password: str) -> User:
        try:
            email = normalise_email(email)
        except AccountError:
            verify_password(password or "", _DUMMY_HASH)
            raise AccountError("Email or password is wrong.", 401)
        if self.throttle.is_blocked(email):
            raise AccountError("Too many failed sign-ins. Try again in 15 minutes.", 429)
        with self._conn() as conn:
            row = conn.execute(
                "SELECT id, email, password_hash, is_admin, email_verified FROM users WHERE email = ?", (email,)
            ).fetchone()
        if row is None:
            verify_password(password or "", _DUMMY_HASH)
            self.throttle.record_failure(email)
            raise AccountError("Email or password is wrong.", 401)
        if not verify_password(password or "", row["password_hash"]):
            self.throttle.record_failure(email)
            with self._conn() as conn:
                self._audit(conn, "user.login_failed", actor_user_id=int(row["id"]))
            raise AccountError("Email or password is wrong.", 401)
        self.throttle.reset(email)
        is_admin = bool(row["is_admin"]) or email in _admin_emails()
        if is_admin and not row["is_admin"]:
            with self._conn() as conn:
                conn.execute("UPDATE users SET is_admin = 1 WHERE id = ?", (row["id"],))
        return User(
            id=int(row["id"]), email=row["email"], is_admin=is_admin, email_verified=bool(row["email_verified"])
        )

    def create_session(self, user: User) -> str:
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._conn() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
            meta = reqctx.get()
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, expires_at, created_at, last_seen_at, ip, user_agent) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (_sha256(token), user.id, now + SESSION_TTL_SECONDS, now, now, meta.get("ip"), meta.get("user_agent")),
            )
            self._audit(conn, "user.login", actor_user_id=user.id)
        return token

    def user_for_session(self, token: str) -> Optional[User]:
        if not token:
            return None
        with self._conn() as conn:
            row = conn.execute(
                "SELECT u.id, u.email, u.is_admin, u.email_verified, s.expires_at, s.last_seen_at FROM sessions s "
                "JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?",
                (_sha256(token),),
            ).fetchone()
            now = time.time()
            if row is None or row["expires_at"] < now:
                return None
            seen = row["last_seen_at"] or now
            if now - seen > SESSION_IDLE_SECONDS:
                # Left signed in and unused: sign out, like a bank app does.
                conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_sha256(token),))
                return None
            if now - seen > 60:  # one write a minute at most
                conn.execute("UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?", (now, _sha256(token)))
        return User(
            id=int(row["id"]),
            email=row["email"],
            is_admin=bool(row["is_admin"]),
            email_verified=bool(row["email_verified"]),
        )

    def list_sessions(self, user: User, current_token: str) -> List[Dict[str, Any]]:
        """The places this person is signed in, newest first. ``id`` is a short handle, not the token."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT token_hash, created_at, last_seen_at, ip, user_agent FROM sessions "
                "WHERE user_id = ? AND expires_at > ? ORDER BY COALESCE(last_seen_at, created_at) DESC",
                (user.id, time.time()),
            ).fetchall()
        current = _sha256(current_token or "")
        return [{"id": r["token_hash"][:16], "created_at": r["created_at"], "last_seen_at": r["last_seen_at"],
                 "ip": r["ip"], "user_agent": r["user_agent"], "current": r["token_hash"] == current} for r in rows]

    def end_session(self, user: User, session_id: str) -> None:
        if not re.fullmatch(r"[0-9a-f]{16}", session_id or ""):
            raise AccountError("No such sign-in.", 404)
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM sessions WHERE user_id = ? AND substr(token_hash, 1, 16) = ?",
                               (user.id, session_id))
            if cur.rowcount == 0:
                raise AccountError("No such sign-in.", 404)
            self._audit(conn, "user.session_end", actor_user_id=user.id)

    def end_other_sessions(self, user: User, keep_token: str) -> int:
        with self._conn() as conn:
            n = conn.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
                             (user.id, _sha256(keep_token or ""))).rowcount
            self._audit(conn, "user.sessions_end_others", actor_user_id=user.id, detail=f"{n} ended")
        return n

    # ---- closing accounts and workspaces --------------------------------------------------
    def check_password(self, user: User, password: str) -> bool:
        with self._conn() as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user.id,)).fetchone()
        return bool(row) and verify_password(password or "", row["password_hash"])

    def deletion_plan(self, user: User) -> tuple[List[str], List[str]]:
        """(workspaces that go with the account, names of workspaces that block it).

        A workspace goes with the account when this person is its only member. It blocks the
        deletion when they are its only owner but other people are in it."""
        delete: List[str] = []
        blocked: List[str] = []
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT m.workspace_id, w.name, m.role, "
                "(SELECT COUNT(*) FROM memberships x WHERE x.workspace_id = m.workspace_id) AS n, "
                "(SELECT COUNT(*) FROM memberships x WHERE x.workspace_id = m.workspace_id AND x.role = 'owner') AS owners "
                "FROM memberships m JOIN workspaces w ON w.id = m.workspace_id WHERE m.user_id = ?",
                (user.id,),
            ).fetchall()
        for r in rows:
            if r["n"] == 1:
                delete.append(r["workspace_id"])
            elif r["role"] == "owner" and r["owners"] == 1:
                blocked.append(r["name"])
        return delete, blocked

    def delete_workspace(self, actor: User, workspace_id: str) -> None:
        """Remove the workspace, its people, keys, invitations and plan. The audit trail stays."""
        with self._conn() as conn:
            conn.execute("DELETE FROM one_time_tokens WHERE workspace_id = ?", (workspace_id,))
            if conn.execute("DELETE FROM workspaces WHERE id = ?", (workspace_id,)).rowcount == 0:
                raise AccountError("No workspace with that id.", 404)
            self._audit(conn, "workspace.close", actor.id, workspace_id)

    def delete_user(self, user: User) -> None:
        """Remove the person, their emails, and their address wherever the activity log mentions it."""
        with self._conn() as conn:
            conn.execute("DELETE FROM one_time_tokens WHERE user_id = ? OR created_by = ? OR email = ?",
                         (user.id, user.id, user.email))
            conn.execute("DELETE FROM outbox WHERE to_email = ?", (user.email,))
            # Other workspaces' activity keeps the fact of an invitation, not the address.
            conn.execute("UPDATE audit_log SET detail = REPLACE(detail, ?, 'a deleted account') WHERE detail LIKE ?",
                         (user.email, f"%{user.email}%"))
            conn.execute("DELETE FROM users WHERE id = ?", (user.id,))
            self._audit(conn, "user.delete", actor_user_id=user.id)

    def revoke_session(self, token: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_sha256(token),))

    def _user_by_email(self, conn: sqlite3.Connection, email: str) -> Optional[sqlite3.Row]:
        return conn.execute("SELECT id, email, is_admin FROM users WHERE email = ?", (email,)).fetchone()

    # ---- workspaces and memberships ------------------------------------------------------
    def create_workspace(self, owner: User, name: str) -> Workspace:
        ws_name = _clean_name(name, "Workspace name")
        workspace_id = "ws_" + secrets.token_hex(8)
        if self._provision is not None:
            # Provision the data file first: a workspace never exists without its own data.
            self._provision(workspace_id)
        with self._conn() as conn:
            now = time.time()
            conn.execute(
                "INSERT INTO workspaces (id, name, suspended, created_at) VALUES (?, ?, 0, ?)",
                (workspace_id, ws_name, now),
            )
            conn.execute(
                "INSERT INTO memberships (user_id, workspace_id, role, created_at) VALUES (?, ?, 'owner', ?)",
                (owner.id, workspace_id, now),
            )
            self._audit(conn, "workspace.create", owner.id, workspace_id, ws_name)
        return Workspace(id=workspace_id, name=ws_name, suspended=False)

    def get_workspace(self, workspace_id: str) -> Optional[Workspace]:
        if not is_valid_workspace_id(workspace_id):
            return None
        with self._conn() as conn:
            row = conn.execute(
                "SELECT id, name, suspended FROM workspaces WHERE id = ?", (workspace_id,)
            ).fetchone()
        if row is None:
            return None
        return Workspace(id=row["id"], name=row["name"], suspended=bool(row["suspended"]))

    def role_in(self, user: User, workspace_id: str) -> Optional[str]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT role FROM memberships WHERE user_id = ? AND workspace_id = ?",
                (user.id, workspace_id),
            ).fetchone()
        return row["role"] if row else None

    def workspaces_for(self, user: User) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT w.id, w.name, w.suspended, m.role FROM memberships m "
                "JOIN workspaces w ON w.id = m.workspace_id WHERE m.user_id = ? ORDER BY w.created_at",
                (user.id,),
            ).fetchall()
        return [
            {"id": r["id"], "name": r["name"], "suspended": bool(r["suspended"]), "role": r["role"]}
            for r in rows
        ]

    def members(self, workspace_id: str) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT u.id, u.email, m.role, m.created_at FROM memberships m "
                "JOIN users u ON u.id = m.user_id WHERE m.workspace_id = ? ORDER BY m.created_at",
                (workspace_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def add_member(self, actor: User, workspace_id: str, email: str, role: str) -> Dict[str, Any]:
        if role not in ROLES:
            raise AccountError(f"Role must be one of: {', '.join(ROLES)}.", 422)
        email = normalise_email(email)
        with self._conn() as conn:
            row = self._user_by_email(conn, email)
            if row is None:
                # Email invitations arrive with the email stage; until then the person signs up first.
                raise AccountError("No account uses that email yet. Ask them to sign up first.", 404)
            conn.execute(
                "INSERT INTO memberships (user_id, workspace_id, role, created_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(user_id, workspace_id) DO UPDATE SET role = excluded.role",
                (row["id"], workspace_id, role, time.time()),
            )
            self._ensure_an_owner(conn, workspace_id)
            self._audit(conn, "member.add", actor.id, workspace_id, f"user {row['id']} as {role}")
        return {"id": int(row["id"]), "email": row["email"], "role": role}

    def remove_member(self, actor: User, workspace_id: str, user_id: int) -> None:
        with self._conn() as conn:
            cur = conn.execute(
                "DELETE FROM memberships WHERE workspace_id = ? AND user_id = ?",
                (workspace_id, int(user_id)),
            )
            if cur.rowcount == 0:
                raise AccountError("That person is not a member of this workspace.", 404)
            self._ensure_an_owner(conn, workspace_id)
            self._audit(conn, "member.remove", actor.id, workspace_id, f"user {int(user_id)}")

    @staticmethod
    def _ensure_an_owner(conn: sqlite3.Connection, workspace_id: str) -> None:
        owners = conn.execute(
            "SELECT COUNT(*) FROM memberships WHERE workspace_id = ? AND role = 'owner'",
            (workspace_id,),
        ).fetchone()[0]
        if owners == 0:
            # Raising inside the transaction rolls the change back.
            raise AccountError("A workspace must keep at least one owner.", 409)

    # ---- preferences -----------------------------------------------------------------------
    def wants_digest(self, user_id: int) -> bool:
        with self._conn() as conn:
            row = conn.execute("SELECT weekly_digest FROM users WHERE id = ?", (int(user_id),)).fetchone()
        return bool(row and row["weekly_digest"])

    def set_digest(self, user: User, on: bool) -> None:
        with self._conn() as conn:
            conn.execute("UPDATE users SET weekly_digest = ? WHERE id = ?", (1 if on else 0, user.id))
            self._audit(conn, "user.digest_on" if on else "user.digest_off", actor_user_id=user.id)

    # ---- one-time links: password reset, email check, invitations --------------------------
    @staticmethod
    def _issue_token(conn: sqlite3.Connection, purpose: str, ttl: float, **fields: Any) -> str:
        raw = secrets.token_urlsafe(32)
        now = time.time()
        conn.execute(
            "INSERT INTO one_time_tokens (token_hash, purpose, user_id, email, workspace_id, role, created_by, "
            "created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _sha256(raw),
                purpose,
                fields.get("user_id"),
                fields.get("email"),
                fields.get("workspace_id"),
                fields.get("role"),
                fields.get("created_by"),
                now,
                now + ttl,
            ),
        )
        return raw

    @staticmethod
    def _take_token(conn: sqlite3.Connection, raw: str, purpose: str) -> sqlite3.Row:
        """Use a link once. Expired, used or unknown links all get the same answer."""
        row = conn.execute(
            "SELECT * FROM one_time_tokens WHERE token_hash = ? AND purpose = ?",
            (_sha256(raw or ""), purpose),
        ).fetchone()
        if row is None or row["used_at"] is not None or row["expires_at"] < time.time():
            raise AccountError(LINK_USED_OR_EXPIRED, 400)
        conn.execute("UPDATE one_time_tokens SET used_at = ? WHERE id = ?", (time.time(), row["id"]))
        return row

    def request_password_reset(self, email: str) -> Optional[tuple[str, str]]:
        """Returns (email, token) when an account uses the email, else None.

        The API answers the same either way, so this can't be used to find accounts.
        """
        try:
            email = normalise_email(email)
        except AccountError:
            return None
        with self._conn() as conn:
            row = self._user_by_email(conn, email)
            if row is None:
                return None
            # Only the newest reset link works.
            conn.execute(
                "UPDATE one_time_tokens SET used_at = ? WHERE purpose = 'reset' AND user_id = ? AND used_at IS NULL",
                (time.time(), row["id"]),
            )
            token = self._issue_token(conn, "reset", RESET_TTL_SECONDS, user_id=int(row["id"]))
            self._audit(conn, "user.reset_requested", actor_user_id=int(row["id"]))
        return row["email"], token

    def reset_password(self, token: str, new_password: str) -> User:
        _check_password(new_password)
        pw_hash = hash_password(new_password)
        with self._conn() as conn:
            row = self._take_token(conn, token, "reset")
            user_id = int(row["user_id"])
            # Following the link proves they can read that inbox, so the email counts as checked.
            conn.execute(
                "UPDATE users SET password_hash = ?, email_verified = 1 WHERE id = ?", (pw_hash, user_id)
            )
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            self._audit(conn, "user.password_reset", actor_user_id=user_id)
            user_row = conn.execute("SELECT email, is_admin FROM users WHERE id = ?", (user_id,)).fetchone()
        self.throttle.reset(user_row["email"])
        return User(id=user_id, email=user_row["email"], is_admin=bool(user_row["is_admin"]), email_verified=True)

    def change_password(self, user: User, current: str, new_password: str, keep_session: str) -> None:
        _check_password(new_password, user.email)
        with self._conn() as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user.id,)).fetchone()
        if row is None or not verify_password(current or "", row["password_hash"]):
            raise AccountError("Your current password is wrong.", 403)
        pw_hash = hash_password(new_password)
        with self._conn() as conn:
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (pw_hash, user.id))
            # Sign out everywhere else; this browser stays signed in.
            conn.execute(
                "DELETE FROM sessions WHERE user_id = ? AND token_hash != ?", (user.id, _sha256(keep_session))
            )
            self._audit(conn, "user.password_change", actor_user_id=user.id)

    def request_email_check(self, user: User) -> str:
        with self._conn() as conn:
            return self._issue_token(conn, "verify", VERIFY_TTL_SECONDS, user_id=user.id, email=user.email)

    def confirm_email(self, token: str) -> str:
        with self._conn() as conn:
            row = self._take_token(conn, token, "verify")
            # The link only counts for the address it was sent to.
            cur = conn.execute(
                "UPDATE users SET email_verified = 1 WHERE id = ? AND email = ?", (row["user_id"], row["email"])
            )
            if cur.rowcount == 0:
                raise AccountError(LINK_USED_OR_EXPIRED, 400)
            self._audit(conn, "user.email_confirmed", actor_user_id=int(row["user_id"]))
        return row["email"]

    def invite(self, actor: User, workspace_id: str, email: str, role: str) -> str:
        if role not in ROLES:
            raise AccountError(f"Role must be one of: {', '.join(ROLES)}.", 422)
        email = normalise_email(email)
        with self._conn() as conn:
            # A new invitation to the same address replaces the old one.
            conn.execute(
                "UPDATE one_time_tokens SET used_at = ? WHERE purpose = 'invite' AND workspace_id = ? "
                "AND email = ? AND used_at IS NULL",
                (time.time(), workspace_id, email),
            )
            token = self._issue_token(
                conn,
                "invite",
                INVITE_TTL_SECONDS,
                email=email,
                workspace_id=workspace_id,
                role=role,
                created_by=actor.id,
            )
            self._audit(conn, "member.invite", actor.id, workspace_id, f"{email} as {role}")
        return token

    def pending_invites(self, workspace_id: str) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id, email, role, created_at, expires_at FROM one_time_tokens "
                "WHERE purpose = 'invite' AND workspace_id = ? AND used_at IS NULL AND expires_at > ? "
                "ORDER BY created_at",
                (workspace_id, time.time()),
            ).fetchall()
        return [dict(r) for r in rows]

    def cancel_invite(self, actor: User, workspace_id: str, invite_id: int) -> None:
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE one_time_tokens SET used_at = ? WHERE id = ? AND purpose = 'invite' "
                "AND workspace_id = ? AND used_at IS NULL",
                (time.time(), int(invite_id), workspace_id),
            )
            if cur.rowcount == 0:
                raise AccountError("No open invitation with that id in this workspace.", 404)
            self._audit(conn, "member.invite_cancel", actor.id, workspace_id, f"invite {int(invite_id)}")

    def accept_invite(self, token: str, password: Optional[str]) -> tuple[User, str, bool]:
        """Join the workspace. Returns (user, workspace_id, created_new_account).

        Someone without an account sets a password here; following the link proves the email is
        theirs. Someone who already has an account is added and signs in as usual.
        """
        if password is not None:
            _check_password(password)
        pw_hash = hash_password(password) if password else None
        with self._conn() as conn:
            row = self._take_token(conn, token, "invite")
            email, workspace_id, role = row["email"], row["workspace_id"], row["role"]
            existing = self._user_by_email(conn, email)
            created = False
            if existing is None:
                if pw_hash is None:
                    raise AccountError("Choose a password to create your account.", 422)
                cur = conn.execute(
                    "INSERT INTO users (email, password_hash, is_admin, email_verified, created_at) "
                    "VALUES (?, ?, ?, 1, ?)",
                    (email, pw_hash, 1 if email in _admin_emails() else 0, time.time()),
                )
                user_id, is_admin, created = int(cur.lastrowid), email in _admin_emails(), True
                self._audit(conn, "user.signup", actor_user_id=user_id, detail="from invitation")
            else:
                user_id, is_admin = int(existing["id"]), bool(existing["is_admin"])
                conn.execute("UPDATE users SET email_verified = 1 WHERE id = ?", (user_id,))
            conn.execute(
                "INSERT INTO memberships (user_id, workspace_id, role, created_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(user_id, workspace_id) DO NOTHING",
                (user_id, workspace_id, role, time.time()),
            )
            self._audit(conn, "member.join", user_id, workspace_id, f"as {role}")
        return User(id=user_id, email=email, is_admin=is_admin, email_verified=True), workspace_id, created

    # ---- API keys ------------------------------------------------------------------------
    def create_api_key(self, actor: User, workspace_id: str, name: str) -> Dict[str, Any]:
        key_name = _clean_name(name, "Key name")
        raw = API_KEY_PREFIX + secrets.token_urlsafe(32)
        with self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO api_keys (workspace_id, name, key_hash, key_prefix, created_by, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (workspace_id, key_name, _sha256(raw), raw[:10], actor.id, time.time()),
            )
            key_id = int(cur.lastrowid)
            self._audit(conn, "api_key.create", actor.id, workspace_id, f"key {key_id}")
        return {"id": key_id, "name": key_name, "key": raw, "prefix": raw[:10]}

    def list_api_keys(self, workspace_id: str) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id, name, key_prefix AS prefix, created_at, revoked_at, last_used_at FROM api_keys "
                "WHERE workspace_id = ? ORDER BY id",
                (workspace_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def revoke_api_key(self, actor: User, workspace_id: str, key_id: int) -> None:
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE api_keys SET revoked_at = ? WHERE id = ? AND workspace_id = ? AND revoked_at IS NULL",
                (time.time(), int(key_id), workspace_id),
            )
            if cur.rowcount == 0:
                raise AccountError("No active key with that id in this workspace.", 404)
            self._audit(conn, "api_key.revoke", actor.id, workspace_id, f"key {int(key_id)}")

    def workspace_for_api_key(self, raw: str) -> Optional[str]:
        if not raw or not raw.startswith(API_KEY_PREFIX):
            return None
        with self._conn() as conn:
            row = conn.execute(
                "SELECT id, workspace_id, last_used_at FROM api_keys WHERE key_hash = ? AND revoked_at IS NULL",
                (_sha256(raw),),
            ).fetchone()
            if row is None:
                return None
            now = time.time()
            if not row["last_used_at"] or now - row["last_used_at"] > 60:  # so owners can spot unused keys
                conn.execute("UPDATE api_keys SET last_used_at = ? WHERE id = ?", (now, row["id"]))
        return row["workspace_id"]

    # ---- platform admin ------------------------------------------------------------------
    def admin_list_workspaces(self) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT w.id, w.name, w.suspended, w.created_at, "
                "(SELECT COUNT(*) FROM memberships m WHERE m.workspace_id = w.id) AS members, "
                "(SELECT COUNT(*) FROM api_keys k WHERE k.workspace_id = w.id AND k.revoked_at IS NULL) AS active_keys "
                "FROM workspaces w ORDER BY w.created_at"
            ).fetchall()
        return [dict(r, suspended=bool(r["suspended"])) for r in rows]

    def admin_list_users(self) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT u.id, u.email, u.is_admin, u.created_at, "
                "(SELECT COUNT(*) FROM memberships m WHERE m.user_id = u.id) AS workspaces "
                "FROM users u ORDER BY u.created_at"
            ).fetchall()
        return [dict(r, is_admin=bool(r["is_admin"])) for r in rows]

    def set_suspended(self, actor: User, workspace_id: str, suspended: bool) -> None:
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE workspaces SET suspended = ? WHERE id = ?", (1 if suspended else 0, workspace_id)
            )
            if cur.rowcount == 0:
                raise AccountError("No workspace with that id.", 404)
            self._audit(
                conn,
                "workspace.suspend" if suspended else "workspace.unsuspend",
                actor.id,
                workspace_id,
            )
