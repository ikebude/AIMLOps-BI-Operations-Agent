"""Bring your own data: upload, draft definitions, confirm, then ask in plain English."""

from __future__ import annotations

import io
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from src.bi_agent import datasets
from src.bi_agent.api import app

PASSWORD = "correct horse battery"

SALES_CSV = (
    "Sale Date,Branch,Product,Qty,Amount (NGN),Receipt No\n"
    "03/01/2025,Ikeja,Garri,2,\"₦4,000\",R1\n"
    "15/01/2025,Lekki,Rice 50kg,1,\"₦85,000\",R2\n"
    "20/02/2025,Ikeja,Rice 50kg,2,\"₦170,000\",R3\n"
    "02/03/2025,Lekki,Garri,5,\"₦10,000\",R4\n"
    "28/03/2025,Ikeja,Garri,1,\"₦2,000\",R5\n"
).encode("utf-8")


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("BI_AGENT_CONTROL_DB", str(tmp_path / "control.db"))
    monkeypatch.setenv("BI_AGENT_WORKSPACE_DIR", str(tmp_path / "workspaces"))
    monkeypatch.delenv("BI_AGENT_API_KEY", raising=False)
    return TestClient(app)


def _signup(client: TestClient, email: str) -> tuple[str, str]:
    r = client.post("/v1/auth/signup", json={"email": email, "password": PASSWORD, "workspace_name": "Shop"})
    assert r.status_code == 201, r.text
    return r.json()["token"], r.json()["workspace"]["id"]


def _h(token: str, ws: str | None = None, **extra: str) -> dict:
    headers = {"Authorization": f"Bearer {token}", **extra}
    if ws:
        headers["X-Workspace-Id"] = ws
    return headers


def _upload_csv(client: TestClient, token: str, ws: str, name: str = "sales", body: bytes = SALES_CSV):
    return client.put(
        f"/v1/workspaces/{ws}/datasets/{name}", content=body, headers=_h(token, **{"Content-Type": "text/csv"})
    )


def test_csv_upload_cleans_columns_and_types(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    r = _upload_csv(client, token, ws, name="My Sales!")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["table"] == "my_sales" and body["rows"] == 5
    types = {c["name"]: c["type"] for c in body["columns"]}
    assert types == {
        "sale_date": "date",
        "branch": "text",
        "product": "text",
        "qty": "number",
        "amount_ngn": "number",
        "receipt_no": "text",
    }
    defs = client.get(f"/v1/workspaces/{ws}/definitions", headers=_h(token)).json()
    t = defs["tables"]["my_sales"]
    assert defs["status"] == "draft"
    assert t["date_column"] == "sale_date" and t["latest_date"] == "2025-03-28"
    assert set(t["measures"]) == {"qty", "amount_ngn"}
    assert set(t["dimensions"]) == {"branch", "product"}  # receipt numbers are identifiers, left out
    assert t["order_column"] == "receipt_no"  # so "how many sales" counts receipts, not lines
    assert "Lekki" in t["dimensions"]["branch"]["values"]


def test_confirmed_definitions_answer_plain_english(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    assert _upload_csv(client, token, ws).status_code == 201

    # A draft isn't used yet: the demo retail compiler still answers.
    defs = client.get(f"/v1/workspaces/{ws}/definitions", headers=_h(token)).json()
    defs["tables"]["sales"]["measures"]["amount_ngn"]["synonyms"] = ["sales", "revenue"]
    defs["tables"]["sales"]["dimensions"]["branch"]["synonyms"] = ["store"]
    saved = client.put(f"/v1/workspaces/{ws}/definitions", json=defs, headers=_h(token))
    assert saved.status_code == 200 and saved.json()["status"] == "draft"
    assert client.post(f"/v1/workspaces/{ws}/definitions/confirm", headers=_h(token)).json()["status"] == "confirmed"

    r = client.post("/v1/ask", json={"question": "Total sales by branch in January 2025"}, headers=_h(token, ws))
    assert r.status_code == 200, r.text
    rows = {row["branch"]: row["total_amount_ngn"] for row in r.json()["rows"]}
    assert rows == {"Lekki": 85000.0, "Ikeja": 4000.0}
    assert r.json()["data_through"] == "2025-03-28"  # the newest sale in the upload, not today
    assert "fixed set of rules" in r.json()["method"]

    r = client.post("/v1/ask", json={"question": "How many sales in Ikeja?"}, headers=_h(token, ws))
    assert r.json()["rows"] == [{"order_count": 3}]  # counted by receipt number

    r = client.post("/v1/ask", json={"question": "qty by month"}, headers=_h(token, ws))
    assert [row["month"] for row in r.json()["rows"]] == ["2025-01", "2025-02", "2025-03"]

    r = client.post("/v1/ask", json={"question": "tell me a joke"}, headers=_h(token, ws))
    assert r.json()["status"] == "not_understood" and "these amounts: amount," in r.json()["summary_text"]


def test_xlsx_upload(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    wb = Workbook()
    sheet = wb.active
    sheet.append(["Month", "Region", "Revenue"])
    sheet.append(["2025-01-31", "North", 1200])
    sheet.append(["2025-02-28", "South", 800])
    buf = io.BytesIO()
    wb.save(buf)
    r = client.put(
        f"/v1/workspaces/{ws}/datasets/regional",
        content=buf.getvalue(),
        headers=_h(token, **{"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}),
    )
    assert r.status_code == 201, r.text
    assert {c["name"]: c["type"] for c in r.json()["columns"]} == {
        "month": "date",
        "region": "text",
        "revenue": "number",
    }


def test_bad_uploads_are_refused(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    token, ws = _signup(client, "ada@b.co")
    pdf = client.put(
        f"/v1/workspaces/{ws}/datasets/x", content=b"%PDF-1.7", headers=_h(token, **{"Content-Type": "application/pdf"})
    )
    assert pdf.status_code == 415
    assert _upload_csv(client, token, ws, body=b"").status_code == 422
    assert _upload_csv(client, token, ws, name="stores").status_code == 409  # demo table name
    monkeypatch.setattr(datasets, "MAX_UPLOAD_BYTES", 100)
    assert _upload_csv(client, token, ws).status_code == 413


def test_definitions_are_checked_against_real_columns(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    _upload_csv(client, token, ws)
    defs = client.get(f"/v1/workspaces/{ws}/definitions", headers=_h(token)).json()
    defs["tables"]["sales"]["measures"]["amount_ngn"]["column"] = "amount; DROP TABLE sales"
    assert client.put(f"/v1/workspaces/{ws}/definitions", json=defs, headers=_h(token)).status_code == 422
    defs = client.get(f"/v1/workspaces/{ws}/definitions", headers=_h(token)).json()
    defs["tables"]["sales"]["measures"]["amount_ngn"]["agg"] = "median"
    assert client.put(f"/v1/workspaces/{ws}/definitions", json=defs, headers=_h(token)).status_code == 422
    assert client.put(
        f"/v1/workspaces/{ws}/definitions", json={"tables": {"sqlite_master": {}}}, headers=_h(token)
    ).status_code == 422


def test_only_owners_upload_and_data_stays_in_its_workspace(client: TestClient) -> None:
    owner, ws = _signup(client, "owner@b.co")
    other, other_ws = _signup(client, "other@b.co")
    analyst, _ = _signup(client, "analyst@b.co")
    client.post(f"/v1/workspaces/{ws}/members", json={"email": "analyst@b.co", "role": "analyst"}, headers=_h(owner))

    assert _upload_csv(client, analyst, ws).status_code == 403
    assert _upload_csv(client, other, ws).status_code == 404
    assert _upload_csv(client, owner, ws).status_code == 201

    names = [d["table"] for d in client.get(f"/v1/workspaces/{ws}/datasets", headers=_h(analyst)).json()["datasets"]]
    assert "sales" in names
    other_names = [
        d["table"] for d in client.get(f"/v1/workspaces/{other_ws}/datasets", headers=_h(other)).json()["datasets"]
    ]
    assert "sales" not in other_names
    leak = client.post("/v1/ask", json={"question": "SELECT * FROM sales"}, headers=_h(other, other_ws))
    assert leak.json()["status"] == "blocked"


def test_remove_demo_data_and_delete_dataset(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    _upload_csv(client, token, ws)
    assert client.get("/v1/kpis/anomalies", headers=_h(token, ws)).status_code == 200

    removed = client.delete(f"/v1/workspaces/{ws}/demo-data", headers=_h(token))
    assert removed.status_code == 200 and set(removed.json()["removed"]) == set(datasets.DEMO_TABLES)
    tables = [d["table"] for d in client.get(f"/v1/workspaces/{ws}/datasets", headers=_h(token)).json()["datasets"]]
    assert tables == ["sales"]
    assert client.get("/v1/kpis/anomalies", headers=_h(token, ws)).status_code == 409
    gone = client.post("/v1/ask", json={"question": "SELECT * FROM stores"}, headers=_h(token, ws))
    assert gone.json()["status"] == "blocked"

    assert client.delete(f"/v1/workspaces/{ws}/datasets/sales", headers=_h(token)).status_code == 204
    assert client.get(f"/v1/workspaces/{ws}/definitions", headers=_h(token)).json()["tables"] == {}
    assert client.delete(f"/v1/workspaces/{ws}/datasets/sales", headers=_h(token)).status_code == 404


def test_draft_suggests_everyday_words(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    _upload_csv(client, token, ws)
    t = client.get(f"/v1/workspaces/{ws}/definitions", headers=_h(token)).json()["tables"]["sales"]
    amount = t["measures"]["amount_ngn"]["synonyms"]
    assert {"amount", "sales", "revenue", "sold"} <= set(amount)
    assert {"units", "quantity", "items"} <= set(t["measures"]["qty"]["synonyms"])
    assert "store" in t["dimensions"]["branch"]["synonyms"]
    # Each word goes to one column only.
    words = [w for kind in ("measures", "dimensions") for e in t[kind].values() for w in e["synonyms"]]
    assert len(words) == len(set(words))


def test_bank_style_export_with_account_lines_on_top_reads_cleanly(client: TestClient) -> None:
    """Nigerian exports often start with account details, write amounts as N15,000 or 25k, and spell phones three ways."""
    body = (
        "Account Name: ADA STORES\n"
        "Statement Period: 01-Jan-2025 to 31-Jan-2025\n"
        "\n"
        "Date,Branch,Customer Phone,Amount\n"
        "03-Jan-2025,Lekki,08031234567,\"N15,000\"\n"
        "04-Jan-2025,Ikeja,+2348031234567,25k\n"
        "05-Jan-2025,Lekki,234 803 123 4567,(2000)\n"
        "06-Jan-2025,Ikeja,08055555555,\"₦1,500.50\"\n"
    ).encode()
    token, ws = _signup(client, "ada@b.co")
    r = _upload_csv(client, token, ws, body=body)
    assert r.status_code == 201, r.text
    assert r.json()["rows"] == 4
    assert any("line 4" in n for n in r.json()["notes"])
    defs = client.get(f"/v1/workspaces/{ws}/definitions", headers=_h(token)).json()
    t = defs["tables"]["sales"]
    assert t["date_column"] == "date_" and t["latest_date"] == "2025-01-06"  # "date" is a reserved word
    assert "amount" in t["measures"]
    from src.bi_agent.workspaces import workspace_data_dir

    with sqlite3.connect(workspace_data_dir(ws) / "retail_ops.db") as conn:
        got = conn.execute("SELECT customer_phone, amount FROM sales ORDER BY date_").fetchall()
    assert got == [("+2348031234567", 15000.0), ("+2348031234567", 25000.0), ("+2348031234567", -2000.0),
                   ("+2348055555555", 1500.5)]
