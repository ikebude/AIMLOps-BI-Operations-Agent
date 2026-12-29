"""The jobs loop: when daily and weekly work runs, and that each backup is opened and checked."""

from __future__ import annotations

import sqlite3
import tarfile
from datetime import datetime
from pathlib import Path

import pytest

from src.bi_agent import backup, jobs


def test_daily_and_weekly_jobs_run_once_at_their_time() -> None:
    monday_6 = datetime(2027, 1, 4, 6, 0, tzinfo=jobs.LAGOS)
    assert jobs.due(monday_6, {}) == ["backup"]
    monday_7 = datetime(2027, 1, 4, 7, 5, tzinfo=jobs.LAGOS)
    assert jobs.due(monday_7, {"backup": "2027-01-04"}) == ["weekly"]
    assert jobs.due(monday_7, {"backup": "2027-01-04", "weekly": "2027-W01"}) == []
    assert jobs.due(datetime(2027, 1, 5, 1, 0, tzinfo=jobs.LAGOS), {"backup": "2027-01-04"}) == []


def test_backup_drill_passes_a_good_archive_and_catches_a_bad_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BI_AGENT_CONTROL_DB", str(tmp_path / "data" / "control.db"))
    monkeypatch.setenv("BI_AGENT_WORKSPACE_DIR", str(tmp_path / "data" / "workspaces"))
    (tmp_path / "data").mkdir()
    with sqlite3.connect(tmp_path / "data" / "control.db") as conn:
        conn.execute("CREATE TABLE users (id INTEGER)")
    archive = backup.make_backup(tmp_path / "backups")
    assert backup.drill(archive) == {f"{archive.name[:-7]}/control.db": 1}

    empty = tmp_path / "backups" / "bi-agent-empty.tar.gz"
    with tarfile.open(empty, "w:gz"):
        pass
    with pytest.raises(RuntimeError):
        backup.drill(empty)


def test_one_run_sends_reminders_and_backs_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BI_AGENT_CONTROL_DB", str(tmp_path / "control.db"))
    monkeypatch.setenv("BI_AGENT_WORKSPACE_DIR", str(tmp_path / "workspaces"))
    monkeypatch.setenv("BI_AGENT_BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.delenv("BI_AGENT_SMTP_HOST", raising=False)
    ran = jobs.run_once(datetime(2027, 1, 5, 3, 0, tzinfo=jobs.LAGOS))
    assert "backup" in ran
    assert list((tmp_path / "backups").glob("bi-agent-*.tar.gz"))
    assert jobs.run_once(datetime(2027, 1, 5, 4, 0, tzinfo=jobs.LAGOS)) == []  # not twice in a day


def test_activity_older_than_a_year_is_forgotten(tmp_path: Path) -> None:
    from src.bi_agent.accounts import ControlPlane

    control = ControlPlane(tmp_path / "control.db")
    user, _ = control.signup("ada@b.co", "correct horse battery", "Shop")
    kept = len(control.audit_entries())
    with control._conn() as conn:
        conn.execute("INSERT INTO audit_log (at, actor_user_id, action) VALUES (?, ?, 'user.login')",
                     (datetime(2020, 1, 1).timestamp(), user.id))
    assert control.forget_old_activity() == 1
    assert len(control.audit_entries()) == kept
