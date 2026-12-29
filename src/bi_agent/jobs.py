"""The server's regular jobs, in one small loop (run as its own container, see deploy/).

    python -m src.bi_agent.jobs

- every 5 minutes: send waiting emails, and renewal reminders 7, 3 and 1 days before a paid plan ends
- every day at 02:00 Lagos time: back up everything, then open the backup to check it (the drill), and drop activity older than 12 months
- every Monday at 07:00 Lagos time: queue the weekly summary emails

When a daily or weekly job last ran is kept in a small file beside the accounts database, so a
restart doesn't run it twice. A job that fails is logged and tried again at its next time.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

from src.bi_agent import backup, billing, mail, own_monitor
from src.bi_agent.workspaces import control_db_path, get_control_plane

LAGOS = timezone(timedelta(hours=1))  # no daylight saving in Nigeria
log = logging.getLogger("bi_agent.jobs")


def _state_path() -> Path:
    return control_db_path().parent / "jobs-state.json"


def _load() -> Dict[str, str]:
    try:
        return json.loads(_state_path().read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _save(state: Dict[str, str]) -> None:
    path = _state_path()
    path.write_text(json.dumps(state))
    path.chmod(0o600)


def due(now: datetime, state: Dict[str, str]) -> List[str]:
    """Which daily or weekly jobs should run at ``now`` (Lagos time) and haven't yet."""
    out = []
    if now.hour >= 2 and state.get("backup") != now.strftime("%Y-%m-%d"):
        out.append("backup")
    if now.weekday() == 0 and now.hour >= 7 and state.get("weekly") != now.strftime("%G-W%V"):
        out.append("weekly")
    return out


def run_once(now: Optional[datetime] = None) -> List[str]:
    now = now or datetime.now(LAGOS)
    state = _load()
    ran = []
    control = get_control_plane()
    try:
        if billing.send_renewal_reminders(control, now.timestamp()):
            ran.append("reminders")
    except Exception:  # noqa: BLE001 - one job must not stop the loop
        log.exception("Renewal reminders failed")
    for job in due(now, state):
        try:
            if job == "backup":
                archive = backup.make_backup(Path(os.getenv("BI_AGENT_BACKUP_DIR", "backups")),
                                             int(os.getenv("BI_AGENT_BACKUP_KEEP", "14")))
                log.info("Backup %s checked: %s", archive.name, backup.drill(archive))
                control.forget_old_activity(now.timestamp())
                state["backup"] = now.strftime("%Y-%m-%d")
            elif job == "weekly":
                log.info("Weekly summaries queued: %s", own_monitor.send_digests())
                state["weekly"] = now.strftime("%G-W%V")
            ran.append(job)
        except Exception:  # noqa: BLE001
            log.exception("Job %s failed; it runs again at its next time", job)
    try:
        mail.send_pending(control)
    except Exception:  # noqa: BLE001
        log.exception("Sending emails failed")
    _save(state)
    return ran


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    log.info("Jobs started")
    while True:
        run_once()
        time.sleep(300)


if __name__ == "__main__":
    main()
