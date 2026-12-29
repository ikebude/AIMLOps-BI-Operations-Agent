"""Round 2: alerts and the weekly summary on a business's own uploaded data."""

from __future__ import annotations

import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.bi_agent import own_monitor
from src.bi_agent.api import app
from src.bi_agent.workspaces import get_control_plane

PASSWORD = "correct horse battery"
DEFS = {
    "status": "confirmed",
    "tables": {
        "shop_sales": {
            "date_column": "date_",
            "measures": {
                "amount_ngn": {"column": "amount_ngn", "label": "sales", "agg": "sum"},
                "qty": {"column": "qty", "label": "units", "agg": "sum"},
            },
            "dimensions": {"branch": {"column": "branch", "label": "branch", "values": ["Ikeja", "Lekki", "Abuja"]}},
        }
    },
}


def _db(path: Path, days: int = 60, drop_day: date | None = None, weekly: bool = False,
        end: date = date(2025, 6, 30), seed: int = 1, all_drop: tuple = ()) -> Path:
    rng = random.Random(seed)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE shop_sales (date_ TEXT, branch TEXT, qty INTEGER, amount_ngn REAL)")
        start = end - timedelta(days=days - 1)
        for i in range(days):
            day = start + timedelta(days=i)
            for branch in ("Ikeja", "Lekki", "Abuja"):
                amount = rng.uniform(90_000, 110_000)
                if weekly:  # busy Saturdays, quiet Sundays: a normal shop week
                    amount *= 2.0 if day.weekday() == 5 else 0.5 if day.weekday() == 6 else 1.0
                if branch == "Lekki" and day == drop_day:
                    amount = 20_000
                if day in all_drop:
                    amount = 15_000
                conn.execute("INSERT INTO shop_sales VALUES (?, ?, ?, ?)", (day.isoformat(), branch, rng.randint(8, 12), amount))
    return path


def test_a_sharp_drop_at_one_branch_is_flagged(tmp_path: Path) -> None:
    db = _db(tmp_path / "d.db", drop_day=date(2025, 6, 28))
    alerts = own_monitor.detect(DEFS, db)
    assert len(alerts) == 1
    a = alerts[0]
    assert (a["date"], a["value"], a["direction"]) == ("2025-06-28", "Lekki", "drop")
    assert a["note"].startswith("Sales for Lekki on 28 Jun came to ₦20,000, 80% below the usual for a Saturday")


def test_a_normal_weekly_rhythm_raises_nothing(tmp_path: Path) -> None:
    """Busy Saturdays and quiet Sundays are compared with earlier Saturdays and Sundays, not with Tuesdays."""
    for seed in range(10):
        assert own_monitor.detect(DEFS, _db(tmp_path / f"w{seed}.db", weekly=True, seed=seed)) == []


def test_a_drop_on_a_busy_saturday_is_still_caught(tmp_path: Path) -> None:
    alerts = own_monitor.detect(DEFS, _db(tmp_path / "d.db", weekly=True, drop_day=date(2025, 6, 28)))
    assert [a["date"] for a in alerts] == ["2025-06-28"]
    assert "usual for a Saturday" in alerts[0]["note"] and "Lekki" in alerts[0]["note"]


def test_holidays_are_not_unusual_days(tmp_path: Path) -> None:
    quiet = (date(2025, 12, 25), date(2025, 12, 26))
    db = _db(tmp_path / "d.db", end=date(2025, 12, 28), all_drop=quiet)
    assert own_monitor.detect(DEFS, db) == []


def test_an_owner_added_closure_day_is_not_unusual(tmp_path: Path) -> None:
    from src.bi_agent import holidays

    db = _db(tmp_path / "d.db", all_drop=(date(2025, 6, 26),))
    assert any(a["date"] == "2025-06-26" for a in own_monitor.detect(DEFS, db))
    holidays.save_extra(tmp_path, [{"date": "2025-06-26", "name": "Stocktaking"}])
    assert all(a["date"] != "2025-06-26" for a in own_monitor.detect(DEFS, db))


def test_days_in_a_row_make_one_alert(tmp_path: Path) -> None:
    db = _db(tmp_path / "d.db", all_drop=(date(2025, 6, 28), date(2025, 6, 29), date(2025, 6, 30)))
    alerts = [a for a in own_monitor.detect(DEFS, db) if a["measure"] == "sales"]
    assert len(alerts) == 1
    a = alerts[0]
    assert (a["date"], a["days_in_a_row"], a["since"]) == ("2025-06-30", 3, "2025-06-28")
    assert "3 days in a row" in a["note"]
    assert "Mostly from" in a["note"]  # every branch fell, so they are named in the business's alert


def test_easter_and_fixed_holidays() -> None:
    from src.bi_agent import holidays

    assert holidays.easter(2026) == date(2026, 4, 5) and holidays.easter(2027) == date(2027, 3, 28)
    cal = holidays.national([2027])
    assert cal[date(2027, 3, 26)] == "Good Friday" and cal[date(2027, 3, 29)] == "Easter Monday"
    assert cal[date(2027, 10, 1)] == "Independence Day"
    assert holidays.near(date(2027, 12, 24), cal) == "Christmas Day"


def test_ordinary_days_raise_nothing(tmp_path: Path) -> None:
    assert own_monitor.detect(DEFS, _db(tmp_path / "d.db")) == []


def test_too_little_history_raises_nothing(tmp_path: Path) -> None:
    db = _db(tmp_path / "d.db", days=15, drop_day=date(2025, 6, 28))
    assert own_monitor.detect(DEFS, db) == []


def test_unconfirmed_meanings_raise_nothing(tmp_path: Path) -> None:
    db = _db(tmp_path / "d.db", drop_day=date(2025, 6, 28))
    assert own_monitor.detect({**DEFS, "status": "draft"}, db) == []
    assert own_monitor.weekly_digest({**DEFS, "status": "draft"}, db)["available"] is False


def test_only_checked_names_reach_sql(tmp_path: Path) -> None:
    db = _db(tmp_path / "d.db")
    bad = {"status": "confirmed", "tables": {"shop_sales": {**DEFS["tables"]["shop_sales"], "date_column": "date_; DROP TABLE x"}}}
    with pytest.raises(ValueError):
        own_monitor.detect(bad, db)


def test_weekly_summary_compares_with_the_week_before(tmp_path: Path) -> None:
    db = _db(tmp_path / "d.db", drop_day=date(2025, 6, 28))
    digest = own_monitor.weekly_digest(DEFS, db, "Ada Stores")
    assert digest["available"] and digest["title"] == "Weekly summary for Ada Stores"
    [table] = digest["tables"]
    assert table["period"] == {"from": "2025-06-24", "to": "2025-06-30"}
    sales = next(m for m in table["measures"] if m["measure"] == "sales")
    with sqlite3.connect(db) as conn:
        expected = conn.execute(
            "SELECT SUM(amount_ngn) FROM shop_sales WHERE date_ >= '2025-06-24' AND date_ <= '2025-06-30'"
        ).fetchone()[0]
    assert sales["this_week"] == round(expected, 2)
    assert sales["top_movers"][0]["value"] == "Lekki"
    assert digest["text"].startswith("Sales: ₦")
    assert "Unusual days:" in digest["text"] and "Lekki" in digest["text"]


# ---- Through the API -----------------------------------------------------------------------


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("BI_AGENT_CONTROL_DB", str(tmp_path / "control.db"))
    monkeypatch.setenv("BI_AGENT_WORKSPACE_DIR", str(tmp_path / "workspaces"))
    for name in ("BI_AGENT_API_KEY", "BI_AGENT_SMTP_HOST", "BI_AGENT_BILLING_ENFORCE"):
        monkeypatch.delenv(name, raising=False)
    return TestClient(app)


def _csv(drop_day: date) -> bytes:
    rng = random.Random(3)
    lines = ["Sale Date,Branch,Qty,Amount (NGN)"]
    day = date(2025, 5, 1)
    while day <= date(2025, 6, 30):
        for branch in ("Ikeja", "Lekki", "Abuja"):
            amount = 20_000 if (branch == "Lekki" and day == drop_day) else rng.randint(90_000, 110_000)
            lines.append(f"{day.strftime('%d/%m/%Y')},{branch},{rng.randint(8, 12)},\"₦{amount:,}\"")
        day += timedelta(days=1)
    return ("\n".join(lines) + "\n").encode()


def test_alerts_and_summary_use_uploaded_data_once_meanings_are_confirmed(client: TestClient) -> None:
    r = client.post("/v1/auth/signup", json={"email": "ada@b.co", "password": PASSWORD, "workspace_name": "Ada Stores"})
    token, ws = r.json()["token"], r.json()["workspace"]["id"]
    h = {"Authorization": f"Bearer {token}", "X-Workspace-Id": ws}
    up = client.put(f"/v1/workspaces/{ws}/datasets/sales", content=_csv(date(2025, 6, 27)), headers={**h, "Content-Type": "text/csv"})
    assert up.status_code == 201, up.text
    client.delete(f"/v1/workspaces/{ws}/demo-data", headers=h)
    assert client.get("/v1/kpis/anomalies", headers=h).status_code == 409  # meanings not confirmed yet

    assert client.post(f"/v1/workspaces/{ws}/definitions/confirm", headers=h).status_code == 200
    alerts = client.get("/v1/kpis/anomalies", headers=h).json()
    assert alerts["source"] == "your_data"
    assert any(a["value"] == "Lekki" and a["date"] == "2025-06-27" for a in alerts["anomalies"])
    digest = client.get("/v1/digest/weekly", headers=h).json()
    assert digest["source"] == "your_data" and digest["title"] == "Weekly summary for Ada Stores"


def test_weekly_emails_go_to_owners_who_want_them(client: TestClient) -> None:
    owner = client.post("/v1/auth/signup", json={"email": "ada@b.co", "password": PASSWORD, "workspace_name": "Ada Stores"}).json()
    ws = owner["workspace"]["id"]
    h = {"Authorization": f"Bearer {owner['token']}", "X-Workspace-Id": ws}
    client.put(f"/v1/workspaces/{ws}/datasets/sales", content=_csv(date(2025, 6, 27)), headers={**h, "Content-Type": "text/csv"})
    client.post(f"/v1/workspaces/{ws}/definitions/confirm", headers=h)
    analyst = client.post("/v1/auth/signup", json={"email": "bola@b.co", "password": PASSWORD, "workspace_name": "B"}).json()
    client.post(f"/v1/workspaces/{ws}/members", json={"email": "bola@b.co", "role": "analyst"}, headers=h)

    assert own_monitor.send_digests() == 1
    with get_control_plane()._conn() as conn:
        rows = conn.execute("SELECT to_email, subject, body FROM outbox WHERE subject LIKE 'Weekly%'").fetchall()
    assert [r["to_email"] for r in rows] == ["ada@b.co"]
    assert "₦" in rows[0]["body"] and "Unusual days" in rows[0]["body"] and "Your account" in rows[0]["body"]

    off = client.put("/v1/me/preferences", json={"weekly_digest": False}, headers={"Authorization": f"Bearer {owner['token']}"})
    assert off.status_code == 200
    assert client.get("/v1/me", headers={"Authorization": f"Bearer {owner['token']}"}).json()["user"]["weekly_digest"] is False
    assert own_monitor.send_digests() == 0
    assert analyst["user"]["weekly_digest"] is True


def test_owners_add_closed_days_and_everyone_sees_the_holidays(client: TestClient) -> None:
    owner = client.post("/v1/auth/signup", json={"email": "ada@b.co", "password": PASSWORD, "workspace_name": "Ada Stores"}).json()
    ws = owner["workspace"]["id"]
    h = {"Authorization": f"Bearer {owner['token']}"}
    r = client.put(f"/v1/workspaces/{ws}/holidays", json={"days": [{"date": "2027-03-10", "name": "Stocktaking"}]}, headers=h)
    assert r.status_code == 200 and r.json()["yours"] == [{"date": "2027-03-10", "name": "Stocktaking"}]
    assert client.put(f"/v1/workspaces/{ws}/holidays", json={"days": [{"date": "10/03/2027"}]}, headers=h).status_code == 400

    got = client.get(f"/v1/workspaces/{ws}/holidays", headers=h).json()
    assert got["yours"][0]["name"] == "Stocktaking"
    assert any(d["name"] == "Independence Day" for d in got["national"])

    analyst = client.post("/v1/auth/signup", json={"email": "bola@b.co", "password": PASSWORD, "workspace_name": "B"}).json()
    client.post(f"/v1/workspaces/{ws}/members", json={"email": "bola@b.co", "role": "analyst"}, headers=h)
    ha = {"Authorization": f"Bearer {analyst['token']}"}
    assert client.get(f"/v1/workspaces/{ws}/holidays", headers=ha).status_code == 200
    assert client.put(f"/v1/workspaces/{ws}/holidays", json={"days": []}, headers=ha).status_code == 403


def test_amounts_that_moved_together_are_one_alert() -> None:
    def alert(measure: str, column: str, change: float, value: str | None = "Lekki") -> dict:
        return {"table": "s", "measure": measure, "column": column, "split": "branch", "value": value, "date": "2025-06-28",
                "direction": "spike", "change_pct": change, "observed": 148.0, "usual": 100.0, "robust_z": 5.0,
                "weekday": "Saturday", "_order": 9}

    # Units come first in the file, but money is what the owner reads first.
    out = own_monitor._finish([alert("units", "qty", 44.0), alert("sales", "sales_naira", 48.0), alert("cost", "cost_naira", 47.0)])
    assert [a["measure"] for a in out] == ["sales"]
    assert out[0]["note"].endswith("Units and cost moved with it.")
    # Cost rising much faster than sales is its own news.
    out = own_monitor._finish([alert("sales", "sales_naira", 35.0), alert("cost", "cost_naira", 90.0)])
    assert {a["measure"] for a in out} == {"sales", "cost"}
    assert all("moved with it" not in a["note"] for a in out)
