"""Plans, monthly usage and payments through Paystack.

Plans set how many questions a workspace can ask each month, how many people it can have and how
many of its own datasets it can keep. Prices are placeholders: set them with the
BI_AGENT_PRICE_<PLAN>_NGN settings before taking money.

Limits are always counted and shown, but only enforced when BI_AGENT_BILLING_ENFORCE=1, so a
server can run without billing until its owner is ready to charge.

Payments are one-off Paystack charges that add 30 days to the plan (renewing early adds to the
days left). Paystack tells the server a payment went through by calling the webhook, signed with
the secret key; the billing page can also ask Paystack directly. No card details ever reach this
server: people pay on Paystack's own checkout page.

Settings:
  BI_AGENT_PAYSTACK_SECRET_KEY   sk_test_... or sk_live_... (keep it in the server's secrets)
  BI_AGENT_BILLING_ENFORCE       1 to enforce plan limits (default 0)
  BI_AGENT_PRICE_STARTER_NGN, BI_AGENT_PRICE_BUSINESS_NGN   monthly prices in naira
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.bi_agent.accounts import AccountError, ControlPlane, User
from src.bi_agent import paystack_sig

PAYSTACK_API = "https://api.paystack.co"
PERIOD_SECONDS = 30 * 24 * 3600
GRACE_SECONDS = 3 * 24 * 3600
# Months paid at once, and how many months' price that costs: a year is ten months' price.
TERMS = {1: 1, 3: 3, 12: 10}
REMIND_DAYS = (7, 3, 1)


@dataclass(frozen=True)
class Plan:
    code: str
    name: str
    price_ngn: int
    questions_per_month: int
    members: int
    datasets: int
    max_upload_mb: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "price_ngn": self.price_ngn,
            "questions_per_month": self.questions_per_month,
            "members": self.members,
            "datasets": self.datasets,
            "max_upload_mb": self.max_upload_mb,
        }


def _price(code: str, default: int) -> int:
    try:
        return max(0, int(os.getenv(f"BI_AGENT_PRICE_{code.upper()}_NGN", str(default))))
    except ValueError:
        return default


def plans() -> Dict[str, Plan]:
    # Placeholder prices; the owner sets real ones.
    return {
        "free": Plan("free", "Free", 0, 200, 2, 3, 5),
        "starter": Plan("starter", "Starter", _price("starter", 15000), 3000, 5, 20, 20),
        "business": Plan("business", "Business", _price("business", 45000), 20000, 25, 50, 20),
    }


def enforcing() -> bool:
    return os.getenv("BI_AGENT_BILLING_ENFORCE", "0").strip() == "1"


def payments_enabled() -> bool:
    return bool(os.getenv("BI_AGENT_PAYSTACK_SECRET_KEY", "").startswith(("sk_test_", "sk_live_")))


def _month(now: Optional[float] = None) -> str:
    return datetime.fromtimestamp(now or time.time(), tz=timezone.utc).strftime("%Y-%m")


class PlanLimit(AccountError):
    """402 Payment Required: the workspace's plan doesn't allow this."""

    def __init__(self, message: str) -> None:
        super().__init__(message, 402)


# ---- Reading the plan ------------------------------------------------------------------


def subscription(control: ControlPlane, workspace_id: str) -> Dict[str, Any]:
    with control._conn() as conn:
        row = conn.execute(
            "SELECT plan, current_period_end, source FROM subscriptions WHERE workspace_id = ?", (workspace_id,)
        ).fetchone()
    catalogue = plans()
    if row is None or row["plan"] not in catalogue:
        return {"plan": "free", "current_period_end": None, "source": None, "lapsed": False}
    end = row["current_period_end"]
    lapsed = row["plan"] != "free" and end is not None and end + GRACE_SECONDS < time.time()
    return {
        "plan": "free" if lapsed else row["plan"],
        "paid_plan": row["plan"],
        "current_period_end": end,
        "source": row["source"],
        "lapsed": lapsed,
    }


def plan_for(control: ControlPlane, workspace_id: str) -> Plan:
    return plans()[subscription(control, workspace_id)["plan"]]


def questions_used(control: ControlPlane, workspace_id: str, month: Optional[str] = None) -> int:
    with control._conn() as conn:
        row = conn.execute(
            "SELECT questions FROM usage WHERE workspace_id = ? AND month = ?", (workspace_id, month or _month())
        ).fetchone()
    return int(row["questions"]) if row else 0


# ---- Counting and limits ---------------------------------------------------------------


def count_question(control: ControlPlane, workspace_id: str) -> None:
    """Count one question; refuse it first when the plan's monthly allowance is used up."""
    plan = plan_for(control, workspace_id)
    month = _month()
    with control._conn() as conn:
        row = conn.execute(
            "SELECT questions FROM usage WHERE workspace_id = ? AND month = ?", (workspace_id, month)
        ).fetchone()
        used = int(row["questions"]) if row else 0
        if enforcing() and used >= plan.questions_per_month:
            raise PlanLimit(
                f"This workspace has asked its {plan.questions_per_month:,} questions for this month on the "
                f"{plan.name} plan. An owner can upgrade on the Billing page."
            )
        conn.execute(
            "INSERT INTO usage (workspace_id, month, questions) VALUES (?, ?, 1) "
            "ON CONFLICT(workspace_id, month) DO UPDATE SET questions = questions + 1",
            (workspace_id, month),
        )


def check_members(control: ControlPlane, workspace_id: str) -> None:
    if not enforcing():
        return
    plan = plan_for(control, workspace_id)
    people = len(control.members(workspace_id)) + len(control.pending_invites(workspace_id))
    if people >= plan.members:
        raise PlanLimit(f"The {plan.name} plan allows {plan.members} people, invitations included. Upgrade to add more.")


def check_dataset(control: ControlPlane, workspace_id: str, existing_tables: List[str], name: str, size: int) -> None:
    if not enforcing():
        return
    plan = plan_for(control, workspace_id)
    if size > plan.max_upload_mb * 1_000_000:
        raise PlanLimit(f"The {plan.name} plan takes files up to {plan.max_upload_mb} MB. Upgrade for larger files.")
    if name not in existing_tables and len(existing_tables) >= plan.datasets:
        raise PlanLimit(f"The {plan.name} plan keeps {plan.datasets} datasets. Delete one or upgrade.")


# ---- Changing the plan -----------------------------------------------------------------


def _extend(conn: Any, workspace_id: str, plan: str, seconds: float, source: str) -> float:
    row = conn.execute(
        "SELECT plan, current_period_end FROM subscriptions WHERE workspace_id = ?", (workspace_id,)
    ).fetchone()
    now = time.time()
    # Days already paid for the same plan carry over; a change of plan starts today.
    start = now
    if row and row["plan"] == plan and row["current_period_end"] and row["current_period_end"] > now:
        start = row["current_period_end"]
    end = start + seconds
    conn.execute(
        "INSERT INTO subscriptions (workspace_id, plan, current_period_end, source, updated_at) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(workspace_id) DO UPDATE SET plan = excluded.plan, current_period_end = excluded.current_period_end, "
        "source = excluded.source, updated_at = excluded.updated_at",
        (workspace_id, plan, end, source, now),
    )
    return end


def admin_set_plan(control: ControlPlane, admin: User, workspace_id: str, plan: str, days: int) -> Dict[str, Any]:
    """For pilots, bank transfers and refunds: give a plan by hand. Recorded in the audit log."""
    if plan not in plans():
        raise AccountError(f"Plan must be one of: {', '.join(plans())}.", 422)
    if not 0 <= days <= 3660:
        raise AccountError("Days must be 0 to 3660.", 422)
    if control.get_workspace(workspace_id) is None:
        raise AccountError("No workspace with that id.", 404)
    with control._conn() as conn:
        if plan == "free" or days == 0:
            conn.execute("DELETE FROM subscriptions WHERE workspace_id = ?", (workspace_id,))
        else:
            conn.execute("DELETE FROM subscriptions WHERE workspace_id = ? AND plan != ?", (workspace_id, plan))
            _extend(conn, workspace_id, plan, days * 86400, "admin")
        control._audit(conn, "billing.admin_set_plan", admin.id, workspace_id, f"{plan} for {days} days")
    return subscription(control, workspace_id)


# ---- Paystack ----------------------------------------------------------------------------


def _paystack(method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    secret = os.environ["BI_AGENT_PAYSTACK_SECRET_KEY"]
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{PAYSTACK_API}{path}", data=data, method=method)
    req.add_header("Authorization", f"Bearer {secret}")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read() or b"{}")
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise AccountError("Paystack can't be reached right now. Try again in a minute.", 502) from exc
    if not payload.get("status"):
        raise AccountError("Paystack refused the request. Check the server's Paystack settings.", 502)
    return payload.get("data") or {}


def start_checkout(control: ControlPlane, user: User, workspace_id: str, plan_code: str, callback_url: str,
                   months: int = 1) -> Dict[str, Any]:
    if not payments_enabled():
        raise AccountError("Payments aren't set up on this server yet.", 503)
    catalogue = plans()
    if plan_code not in catalogue or catalogue[plan_code].price_ngn <= 0:
        raise AccountError("Choose a paid plan.", 422)
    if not user.email_verified:
        raise AccountError("Confirm your email before paying, so receipts reach you.", 403)
    if months not in TERMS:
        raise AccountError("Pay for 1, 3 or 12 months.", 422)
    plan = catalogue[plan_code]
    reference = "bia_" + secrets.token_hex(12)
    amount_kobo = plan.price_ngn * 100 * TERMS[months]
    with control._conn() as conn:
        conn.execute(
            "INSERT INTO payments (reference, workspace_id, plan, amount_kobo, status, created_by, created_at, months) "
            "VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)",
            (reference, workspace_id, plan_code, amount_kobo, user.id, time.time(), months),
        )
        control._audit(conn, "billing.checkout", user.id, workspace_id, f"{plan_code} x{months} {reference}")
    data = _paystack(
        "POST",
        "/transaction/initialize",
        {
            "email": user.email,
            "amount": amount_kobo,
            "currency": "NGN",
            "reference": reference,
            "callback_url": callback_url,
            "metadata": {"workspace_id": workspace_id, "plan": plan_code, "months": months},
        },
    )
    url = str(data.get("authorization_url", ""))
    parsed = urllib.parse.urlparse(url)
    # Only ever send people to Paystack's own checkout.
    if parsed.scheme != "https" or not (parsed.hostname or "").endswith(".paystack.com"):
        raise AccountError("Paystack returned an unexpected checkout address.", 502)
    return {"authorization_url": url, "reference": reference}


def _apply_payment(control: ControlPlane, reference: str, amount: int, currency: str, status: str) -> bool:
    """Mark a payment paid and extend the plan. Safe to call more than once for the same payment."""
    with control._conn() as conn:
        row = conn.execute("SELECT * FROM payments WHERE reference = ?", (reference,)).fetchone()
        if row is None:
            return False
        if row["status"] == "paid":
            return True
        if status != "success" or currency != "NGN" or int(amount) != int(row["amount_kobo"]):
            conn.execute(
                "UPDATE payments SET status = 'failed', detail = ? WHERE reference = ?",
                (f"status {status}, {currency} {amount}", reference),
            )
            return False
        conn.execute("UPDATE payments SET status = 'paid', paid_at = ? WHERE reference = ?", (time.time(), reference))
        end = _extend(conn, row["workspace_id"], row["plan"], PERIOD_SECONDS * int(row["months"] or 1), "paystack")
        control._audit(
            conn, "billing.paid", row["created_by"], row["workspace_id"],
            f"{row['plan']} {reference} until {datetime.fromtimestamp(end, tz=timezone.utc):%Y-%m-%d}",
        )
    return True


def verify_signature(raw_body: bytes, signature: str, new_signature: str = "") -> bool:
    """The newer timed Paystack-Signature (webhook signing secret) or the older x-paystack-signature."""
    return paystack_sig.verify(
        raw_body,
        new_header=new_signature,
        legacy_header=signature,
        webhook_secret=os.getenv("BI_AGENT_PAYSTACK_WEBHOOK_SECRET", ""),
        secret_key=os.getenv("BI_AGENT_PAYSTACK_SECRET_KEY", ""),
    )


def handle_webhook(control: ControlPlane, raw_body: bytes, signature: str, new_signature: str = "") -> bool:
    """Returns False when the signature is wrong. Unknown events are accepted and ignored."""
    if not verify_signature(raw_body, signature, new_signature):
        return False
    try:
        event = json.loads(raw_body)
    except ValueError:
        return True
    if event.get("event") == "charge.success":
        data = event.get("data") or {}
        _apply_payment(
            control, str(data.get("reference", "")), int(data.get("amount") or 0),
            str(data.get("currency", "")), str(data.get("status", "")),
        )
    return True


def verify_payment(control: ControlPlane, workspace_id: str, reference: str) -> Dict[str, Any]:
    """Ask Paystack directly, for when the webhook is slow. Only this workspace's payments."""
    if not payments_enabled():
        raise AccountError("Payments aren't set up on this server yet.", 503)
    with control._conn() as conn:
        row = conn.execute(
            "SELECT status FROM payments WHERE reference = ? AND workspace_id = ?", (reference, workspace_id)
        ).fetchone()
    if row is None:
        raise AccountError("No payment with that reference in this workspace.", 404)
    if row["status"] != "paid":
        data = _paystack("GET", f"/transaction/verify/{urllib.parse.quote(reference, safe='')}")
        _apply_payment(control, reference, int(data.get("amount") or 0), str(data.get("currency", "")), str(data.get("status", "")))
    return status(control, workspace_id, include_payments=True)


# ---- What the billing page shows -------------------------------------------------------


def status(control: ControlPlane, workspace_id: str, include_payments: bool = False) -> Dict[str, Any]:
    sub = subscription(control, workspace_id)
    plan = plans()[sub["plan"]]
    out: Dict[str, Any] = {
        "plan": plan.to_dict(),
        "current_period_end": sub["current_period_end"],
        "lapsed": sub["lapsed"],
        "usage": {
            "month": _month(),
            "questions": questions_used(control, workspace_id),
            "members": len(control.members(workspace_id)) + len(control.pending_invites(workspace_id)),
        },
        "enforced": enforcing(),
        "payments_enabled": payments_enabled(),
        "plans": [p.to_dict() for p in plans().values()],
        "terms": [{"months": m, "pay_for_months": n} for m, n in TERMS.items()],
    }
    if include_payments:
        with control._conn() as conn:
            rows = conn.execute(
                "SELECT reference, plan, amount_kobo, months, status, created_at, paid_at FROM payments "
                "WHERE workspace_id = ? ORDER BY created_at DESC LIMIT 50",
                (workspace_id,),
            ).fetchall()
        out["payments"] = [dict(r) for r in rows]
    return out


# ---- Reminders before a paid period ends ------------------------------------------------


def _owners(control: ControlPlane, workspace_id: str) -> List[str]:
    return [m["email"] for m in control.members(workspace_id) if m.get("role") == "owner"]


def send_renewal_reminders(control: ControlPlane, now: Optional[float] = None) -> int:
    """Email owners 7, 3 and 1 days before a paid period ends, and once when the plan has stopped.

    Plans are paid ahead, not charged automatically, so without these an owner finds out when
    questions stop working. Each reminder goes once per period; paying again starts a new period.
    """
    from src.bi_agent import mail  # mail imports accounts; keep billing importable on its own

    now = time.time() if now is None else now
    sent = 0
    with control._conn() as conn:
        rows = conn.execute(
            "SELECT s.workspace_id, s.plan, s.current_period_end, w.name FROM subscriptions s "
            "JOIN workspaces w ON w.id = s.workspace_id WHERE s.plan != 'free' AND s.current_period_end IS NOT NULL"
        ).fetchall()
    catalogue = plans()
    for row in rows:
        end = float(row["current_period_end"])
        left = end - now
        if left > 0:
            days = int(-(-left // 86400))  # whole days, rounded up
            if days > max(REMIND_DAYS):
                continue
            # The nearest step only: 2 days left sends the 3-day reminder once, not the 7-day one too.
            kind = f"{min(d for d in REMIND_DAYS if days <= d)}d"
        elif now > end + GRACE_SECONDS:
            kind, days = "ended", 0
        else:
            continue
        with control._conn() as conn:
            done = conn.execute(
                "INSERT OR IGNORE INTO reminders_sent (workspace_id, period_end, kind, sent_at) VALUES (?, ?, ?, ?)",
                (row["workspace_id"], end, kind, now),
            ).rowcount
        if not done:
            continue
        plan_name = catalogue[row["plan"]].name if row["plan"] in catalogue else row["plan"]
        when = datetime.fromtimestamp(end, tz=timezone.utc).strftime("%d %B %Y")
        if kind == "ended":
            subject = f"{row['name']}: your {plan_name} plan has stopped"
            body = (f"The {plan_name} plan for {row['name']} ended on {when}, and the workspace is now on the free plan. "
                    "Your data is still there. Pay for any plan on the Plan and billing page to carry on where you left off.")
        else:
            n = days  # the real count, which can be below the step that triggered it
            subject = f"{row['name']}: your {plan_name} plan ends in {n} day{'s' if n != 1 else ''}"
            body = (f"The {plan_name} plan for {row['name']} is paid up to {when}. Plans don't renew by themselves, "
                    "so pay for the next month (or 3 or 12 months; a year costs ten months) on the Plan and billing page "
                    "to keep it running. If you'd rather stop, there's nothing to do: the workspace moves to the free plan "
                    f"{GRACE_SECONDS // 86400} days after the end date and your data stays.")
        link = f"{mail.public_url()}/app/#/billing"
        for email in _owners(control, row["workspace_id"]):
            mail.enqueue(control, email, subject, f"{body}\n\n{link}\n\n{mail.APP_NAME}", send_now=False)
            sent += 1
    return sent
