"""Per-workspace business data: each workspace has its own SQLite file and engine.

Until customers can bring their own data (stage 3), a new workspace starts with a copy of
the synthetic Nigerian retail database, so the product works the moment someone signs up.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Optional, Tuple

from src.bi_agent.accounts import ControlPlane, is_valid_workspace_id
from src.bi_agent.datasets import list_tables, load_definitions
from src.bi_agent.demo_compiler import DemoCompiler
from src.bi_agent.engine import BIOperationsEngine
from src.bi_agent.generic_compiler import GenericSemanticCompiler
from src.bi_agent.monitor import KPIAnomalyMonitor
from src.bi_agent.seed import DEFAULT_DATA_DIR, RetailDatabase, seed_all
from src.bi_agent.sql_guard import SQLGuard

MAX_CACHED_ENGINES = 32


def control_db_path() -> Path:
    return Path(os.getenv("BI_AGENT_CONTROL_DB", str(DEFAULT_DATA_DIR / "control.db")))


def workspace_root() -> Path:
    return Path(os.getenv("BI_AGENT_WORKSPACE_DIR", str(DEFAULT_DATA_DIR / "workspaces")))


def workspace_data_dir(workspace_id: str) -> Path:
    # The id format is checked before it ever becomes part of a path.
    if not is_valid_workspace_id(workspace_id):
        raise ValueError("invalid workspace id")
    return workspace_root() / workspace_id


def provision_workspace_data(workspace_id: str) -> None:
    """Give a new workspace its own copy of the demo database."""
    target_dir = workspace_data_dir(workspace_id)
    target_dir.mkdir(parents=True, exist_ok=False)
    source = DEFAULT_DATA_DIR / "retail_ops.db"
    if not source.exists():
        seed_all()
    src_conn = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
    dst_conn = sqlite3.connect(target_dir / "retail_ops.db")
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()


def remove_workspace_data(workspace_id: str) -> None:
    """Delete a workspace's database and definitions from disk."""
    shutil.rmtree(workspace_data_dir(workspace_id), ignore_errors=True)


class WorkspaceRuntime:
    """Caches one database, engine and monitor per workspace (least recently used first out)."""

    def __init__(self) -> None:
        self._cache: "OrderedDict[str, Tuple[RetailDatabase, BIOperationsEngine, KPIAnomalyMonitor]]" = (
            OrderedDict()
        )
        self._lock = threading.Lock()

    def components(self, workspace_id: str) -> Tuple[RetailDatabase, BIOperationsEngine, KPIAnomalyMonitor]:
        data_dir = workspace_data_dir(workspace_id)
        key = str(data_dir)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        if not (data_dir / "retail_ops.db").exists():
            raise FileNotFoundError(f"workspace data missing for {workspace_id}")
        # SQLite only: its read-only connection enforces the time and size limits.
        db = RetailDatabase(data_dir=data_dir, prefer_duckdb=False)
        tables = list_tables(data_dir / "retail_ops.db")
        definitions = load_definitions(data_dir)
        # The guard allows exactly the tables this workspace holds.
        guard = SQLGuard(allowed_tables=tables)
        if definitions.get("status") == "confirmed":
            compiler = GenericSemanticCompiler(definitions)
        elif {"stores", "products", "daily_sales", "staff"}.issubset(tables):
            compiler = DemoCompiler(db)
        else:
            compiler = GenericSemanticCompiler({"tables": {}})
        engine = BIOperationsEngine(db=db, guard=guard, compiler=compiler)  # type: ignore[arg-type]
        built = (db, engine, KPIAnomalyMonitor(db=db))
        with self._lock:
            self._cache[key] = built
            while len(self._cache) > MAX_CACHED_ENGINES:
                self._cache.popitem(last=False)
        return built

    def invalidate(self, workspace_id: str) -> None:
        """Forget a workspace's cached engine after its data or definitions change."""
        with self._lock:
            self._cache.pop(str(workspace_data_dir(workspace_id)), None)


_control: Optional[ControlPlane] = None
_control_path: Optional[Path] = None
_runtime = WorkspaceRuntime()
_control_lock = threading.Lock()


def get_control_plane() -> ControlPlane:
    """One control plane per configured path (tests point the env var at a temp file)."""
    global _control, _control_path
    path = control_db_path()
    with _control_lock:
        if _control is None or _control_path != path:
            _control = ControlPlane(path, provision_workspace=provision_workspace_data)
            _control_path = path
        return _control


def get_runtime() -> WorkspaceRuntime:
    return _runtime
