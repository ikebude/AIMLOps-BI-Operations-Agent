"""Paying ahead for 3 or 12 months, and the reminders before a paid plan ends."""

from __future__ import annotations

import dataclasses
import time
from pathlib import Path

import pytest

from src.bi_agent import billing
from src.bi_agent.accounts import AccountError, ControlPlane

PASSWORD = "correct horse battery"
DAY = 86400


@pytest.fixture()
def control(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ControlPlane:
    for name in ("BI_AGENT_SMTP_HOST", "BI_AGENT_PAYSTACK_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    return ControlPlane(tmp_path / "control.db", provision_workspace=lambda ws_id: None)


def _paid(control: ControlPlane, end: float) -> str:
    user, ws = control.signup("ada@b.co", PASSWORD, "Ada Stores")
    with control._conn() as conn:
        conn.execute(
            "INSERT INTO subscriptions (workspace_id, plan, current_period_end, source, updated_at) VALUES (?, 'starter', ?, 'paystack', ?)",
            (ws.id, end, time.time()),
        )
    return ws.id


def _outbox(control: ControlPlane) -> list:
    with control._conn() as conn:
        return [r["subject"] for r in conn.execute("SELECT subject FROM outbox ORDER BY id")]


def test_reminders_go_7_3_and_1_days_before_once_each(control: ControlPlane) -> None:
    now = time.time()
    _paid(control, now + 6.5 * DAY)
    assert billing.send_renewal_reminders(control, now) == 1
    assert billing.send_renewal_reminders(control, now + 3600) == 0  # not again an hour later
    assert billing.send_renewal_reminders(control, now + 4 * DAY) == 1  # 2.5 days left: the 3-day one
    assert billing.send_renewal_reminders(control, now + 6 * DAY) == 1  # half a day left
    subjects = _outbox(control)
    assert subjects == ["Ada Stores: your Starter plan ends in 7 days", "Ada Stores: your Starter plan ends in 3 days",
                        "Ada Stores: your Starter plan ends in 1 day"]


def test_one_email_when_the_plan_has_stopped(control: ControlPlane) -> None:
    now = time.time()
    _paid(control, now - (billing.GRACE_SECONDS + DAY))
    assert billing.send_renewal_reminders(control, now) == 1
    assert billing.send_renewal_reminders(control, now + DAY) == 0
    assert _outbox(control) == ["Ada Stores: your Starter plan has stopped"]


def test_nothing_far_from_the_end_or_on_free(control: ControlPlane) -> None:
    now = time.time()
    _paid(control, now + 20 * DAY)
    control.signup("bola@b.co", PASSWORD, "Free Shop")
    assert billing.send_renewal_reminders(control, now) == 0


def test_a_year_costs_ten_months_and_adds_twelve(control: ControlPlane, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BI_AGENT_PAYSTACK_SECRET_KEY", "sk_test_x")
    seen = {}
    monkeypatch.setattr(billing, "_paystack", lambda m, p, body=None: seen.update(body or {}) or
                        {"authorization_url": "https://checkout.paystack.com/abc"})
    user, ws = control.signup("ada@b.co", PASSWORD, "Ada Stores")
    user = dataclasses.replace(user, email_verified=True)
    ref = billing.start_checkout(control, user, ws.id, "starter", "https://x/app", months=12)["reference"]
    price = billing.plans()["starter"].price_ngn
    assert seen["amount"] == price * 100 * 10
    assert billing._apply_payment(control, ref, price * 100 * 10, "NGN", "success")
    end = billing.subscription(control, ws.id)["current_period_end"]
    assert abs(end - (time.time() + 12 * billing.PERIOD_SECONDS)) < 60
    with pytest.raises(AccountError):
        billing.start_checkout(control, user, ws.id, "starter", "https://x/app", months=5)
