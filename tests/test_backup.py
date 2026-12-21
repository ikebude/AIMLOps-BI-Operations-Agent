"""Stage 8: backups hold accounts and every workspace's data, and old ones are pruned."""

from __future__ import annotations

import sqlite3
import tarfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.bi_agent import backup
from src.bi_agent.api import app


def test_backup_holds_accounts_and_workspace_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BI_AGENT_CONTROL_DB", str(tmp_path / "control.db"))
    monkeypatch.setenv("BI_AGENT_WORKSPACE_DIR", str(tmp_path / "workspaces"))
    client = TestClient(app)
    r = client.post("/v1/auth/signup", json={"email": "ada@b.co", "password": "correct horse battery", "workspace_name": "Shop"})
    token, ws = r.json()["token"], r.json()["workspace"]["id"]
    up = client.put(
        f"/v1/workspaces/{ws}/datasets/sales",
        content=b"day,amount\n2025-01-01,10\n2025-01-02,20\n",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "text/csv"},
    )
    assert up.status_code == 201

    out = backup.make_backup(tmp_path / "backups", keep=5)
    assert out.name.startswith("bi-agent-") and out.name.endswith(".tar.gz")
    assert oct(out.stat().st_mode & 0o777) == "0o600"
    extract = tmp_path / "restore"
    with tarfile.open(out) as tar:
        tar.extractall(extract, filter="data")
    [folder] = list(extract.iterdir())
    with sqlite3.connect(folder / "control.db") as conn:
        assert conn.execute("SELECT email FROM users").fetchall() == [("ada@b.co",)]
    with sqlite3.connect(folder / "workspaces" / ws / "retail_ops.db") as conn:
        assert conn.execute("SELECT SUM(amount) FROM sales").fetchone()[0] == 30
    assert (folder / "workspaces" / ws / "definitions.json").exists()


def test_old_backups_are_pruned(tmp_path: Path) -> None:
    for day in range(1, 6):
        (tmp_path / f"bi-agent-202612{day:02d}-000000.tar.gz").write_bytes(b"x")
    (tmp_path / "keep-me.txt").write_text("not a backup")
    removed = backup._prune(tmp_path, keep=2)
    assert [p.name for p in removed] == [f"bi-agent-202612{d:02d}-000000.tar.gz" for d in (1, 2, 3)]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "bi-agent-20261204-000000.tar.gz", "bi-agent-20261205-000000.tar.gz", "keep-me.txt",
    ]
