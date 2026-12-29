"""Back up everything the app keeps: accounts (control.db) and every workspace's data.

Uses SQLite's online backup, so it is safe while the app is running. Each run writes one
``bi-agent-YYYYmmdd-HHMMSS.tar.gz`` into BI_AGENT_BACKUP_DIR and keeps the newest
BI_AGENT_BACKUP_KEEP (default 14). Copy those files off the server too (see docs/GOING_LIVE.md):
a backup on the same disk doesn't survive losing the disk.

Run: python -m src.bi_agent.backup
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import List

from src.bi_agent.workspaces import control_db_path, workspace_root


def _copy_sqlite(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True) as source, sqlite3.connect(dest) as target:
        source.backup(target)


def make_backup(backup_dir: Path, keep: int = 14) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    with tempfile.TemporaryDirectory() as tmp:
        staging = Path(tmp) / f"bi-agent-{stamp}"
        control = control_db_path()
        if control.exists():
            _copy_sqlite(control, staging / "control.db")
        root = workspace_root()
        if root.is_dir():
            for ws_dir in sorted(p for p in root.iterdir() if p.is_dir()):
                for item in ws_dir.iterdir():
                    target = staging / "workspaces" / ws_dir.name / item.name
                    if item.suffix == ".db":
                        _copy_sqlite(item, target)
                    elif item.is_file() and item.suffix == ".json":
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(item, target)
        out = backup_dir / f"bi-agent-{stamp}.tar.gz"
        partial = out.with_suffix(".partial")
        with tarfile.open(partial, "w:gz") as tar:
            tar.add(staging, arcname=staging.name)
        partial.rename(out)
    os.chmod(out, 0o600)
    _prune(backup_dir, keep)
    return out


def drill(archive: Path) -> dict:
    """Open a backup the way a restore would and check every database in it is whole.

    A backup that was never opened is a hope, not a backup. Returns {file: tables}; raises on damage.
    """
    counts = {}
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(tmp, filter="data")
        for db in sorted(Path(tmp).rglob("*.db")):
            with sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True) as conn:
                verdict = conn.execute("PRAGMA integrity_check").fetchone()[0]
                if verdict != "ok":
                    raise RuntimeError(f"{db.name} in {archive.name} is damaged: {verdict}")
                tables = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'").fetchone()[0]
            counts[str(db.relative_to(tmp))] = tables
    if not any(name.endswith("control.db") for name in counts):
        raise RuntimeError(f"{archive.name} has no accounts database")
    return counts


def _prune(backup_dir: Path, keep: int) -> List[Path]:
    archives = sorted(backup_dir.glob("bi-agent-*.tar.gz"))
    removed = archives[: max(0, len(archives) - keep)]
    for old in removed:
        old.unlink()
    return removed


def main() -> int:
    backup_dir = Path(os.getenv("BI_AGENT_BACKUP_DIR", "backups"))
    keep = int(os.getenv("BI_AGENT_BACKUP_KEEP", "14"))
    out = make_backup(backup_dir, keep)
    print(f"Backup written: {out} ({out.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
