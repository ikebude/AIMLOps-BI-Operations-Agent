"""Outgoing email: an outbox in control.db, sent over SMTP when the server has SMTP settings.

Every email is written to the outbox first, so nothing is lost if the mail server is down; a
background thread sends what's waiting and retries up to MAX_ATTEMPTS times. Once an email is
sent, its body is cleared, because bodies hold one-time links.

Without SMTP settings nothing leaves the server. The person running it can read waiting emails
with ``python -m src.bi_agent.mail pending`` (handy on a laptop); the admin API only ever shows
addresses, subjects and status, never bodies.

Settings:
  BI_AGENT_SMTP_HOST, BI_AGENT_SMTP_PORT (587), BI_AGENT_SMTP_USER, BI_AGENT_SMTP_PASSWORD,
  BI_AGENT_SMTP_FROM, BI_AGENT_SMTP_SECURITY (starttls | ssl | none; default starttls),
  BI_AGENT_PUBLIC_URL (the address people open, used in links; default http://127.0.0.1:8000)
"""

from __future__ import annotations

import os
import smtplib
import ssl
import sys
import threading
import time
from email.message import EmailMessage
from email.utils import make_msgid
from typing import Any, Dict, List, Optional

from src.bi_agent.accounts import ControlPlane

APP_NAME = "BI Operations Agent"
MAX_ATTEMPTS = 5
_send_lock = threading.Lock()


def public_url() -> str:
    return os.getenv("BI_AGENT_PUBLIC_URL", "http://127.0.0.1:8000").rstrip("/")


def link(kind: str, token: str) -> str:
    # The token goes after '#', so browsers never send it to the server or in a Referer header.
    return f"{public_url()}/app/#{kind}={token}"


def smtp_configured() -> bool:
    return bool(os.getenv("BI_AGENT_SMTP_HOST") and os.getenv("BI_AGENT_SMTP_FROM"))


def enqueue(control: ControlPlane, to_email: str, subject: str, body: str, send_now: bool = True) -> int:
    with control._conn() as conn:
        cur = conn.execute(
            "INSERT INTO outbox (to_email, subject, body, created_at) VALUES (?, ?, ?, ?)",
            (to_email, subject, body, time.time()),
        )
        email_id = int(cur.lastrowid)
    if send_now and smtp_configured():
        threading.Thread(target=send_pending, args=(control,), daemon=True).start()
    return email_id


def _smtp_send(msg: EmailMessage) -> None:
    host = os.environ["BI_AGENT_SMTP_HOST"]
    port = int(os.getenv("BI_AGENT_SMTP_PORT", "587"))
    security = os.getenv("BI_AGENT_SMTP_SECURITY", "starttls").lower()
    user = os.getenv("BI_AGENT_SMTP_USER", "")
    password = os.getenv("BI_AGENT_SMTP_PASSWORD", "")
    context = ssl.create_default_context()
    if security == "ssl":
        server: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=20, context=context)
    else:
        server = smtplib.SMTP(host, port, timeout=20)
    with server:
        if security == "starttls":
            server.starttls(context=context)
        if user:
            server.login(user, password)
        server.send_message(msg)


def send_pending(control: ControlPlane) -> int:
    """Send waiting emails. Returns how many went out."""
    if not smtp_configured():
        return 0
    sent = 0
    with _send_lock:
        with control._conn() as conn:
            rows = conn.execute(
                "SELECT id, to_email, subject, body FROM outbox WHERE sent_at IS NULL AND attempts < ? ORDER BY id",
                (MAX_ATTEMPTS,),
            ).fetchall()
        for row in rows:
            msg = EmailMessage()
            msg["From"] = os.environ["BI_AGENT_SMTP_FROM"]
            msg["To"] = row["to_email"]
            msg["Subject"] = row["subject"]
            msg["Message-ID"] = make_msgid()
            msg.set_content(row["body"])
            try:
                _smtp_send(msg)
            except (smtplib.SMTPException, OSError) as exc:
                with control._conn() as conn:
                    conn.execute(
                        "UPDATE outbox SET attempts = attempts + 1, last_error = ? WHERE id = ?",
                        (f"{type(exc).__name__}: {str(exc)[:200]}", row["id"]),
                    )
                continue
            with control._conn() as conn:
                conn.execute(
                    "UPDATE outbox SET attempts = attempts + 1, sent_at = ?, body = '', last_error = NULL WHERE id = ?",
                    (time.time(), row["id"]),
                )
            sent += 1
    return sent


def outbox_status(control: ControlPlane, limit: int = 100) -> List[Dict[str, Any]]:
    """For the admin page: no bodies, since they hold one-time links."""
    with control._conn() as conn:
        rows = conn.execute(
            "SELECT id, to_email, subject, created_at, sent_at, attempts, last_error FROM outbox "
            "ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    return [dict(r) for r in rows]


# ---- The emails themselves --------------------------------------------------------------


def _footer() -> str:
    return f"\n\nIf you didn't expect this email, you can ignore it.\n{APP_NAME}"


def send_password_reset(control: ControlPlane, email: str, token: str) -> None:
    body = (
        "Someone asked to reset the password for your account.\n\n"
        f"Choose a new password here (the link works once, for one hour):\n{link('reset', token)}"
        + _footer()
    )
    enqueue(control, email, f"Reset your {APP_NAME} password", body)


def send_email_check(control: ControlPlane, email: str, token: str) -> None:
    body = (
        "Please confirm this is your email address.\n\n"
        f"Confirm it here (the link works once, for two days):\n{link('verify', token)}" + _footer()
    )
    enqueue(control, email, f"Confirm your email for {APP_NAME}", body)


def send_invite(control: ControlPlane, email: str, token: str, workspace_name: str, inviter: str, role: str) -> None:
    what = "manage" if role == "owner" else "ask questions about the data in"
    body = (
        f"{inviter} invited you to {what} the workspace \"{workspace_name}\".\n\n"
        f"Join here (the link works once, for seven days):\n{link('invite', token)}" + _footer()
    )
    enqueue(control, email, f"{inviter} invited you to {workspace_name}", body)


def send_password_changed(control: ControlPlane, email: str) -> None:
    body = (
        "The password for your account was just changed, and you were signed out on other devices.\n\n"
        f"If this wasn't you, reset it now at {public_url()}/app/ and choose \"Forgot password\"."
        f"\n\n{APP_NAME}"
    )
    enqueue(control, email, f"Your {APP_NAME} password was changed", body)


def _main(argv: List[str]) -> int:
    from src.bi_agent.workspaces import get_control_plane

    control = get_control_plane()
    if argv[:1] == ["send"]:
        print(f"Sent {send_pending(control)} email(s).")
        return 0
    if argv[:1] == ["pending"]:
        with control._conn() as conn:
            rows = conn.execute(
                "SELECT id, to_email, subject, body, attempts, last_error FROM outbox WHERE sent_at IS NULL ORDER BY id"
            ).fetchall()
        for r in rows:
            print(f"--- #{r['id']} to {r['to_email']}: {r['subject']} (tries {r['attempts']})")
            if r["last_error"]:
                print(f"last error: {r['last_error']}")
            print(r["body"])
        if not rows:
            print("No emails waiting.")
        return 0
    print("usage: python -m src.bi_agent.mail [pending|send]")
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
