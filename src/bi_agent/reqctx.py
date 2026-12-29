"""Who made the current request: a request id, the client address and its browser.

The middleware in api.py sets these for each request; the audit log reads them, so every entry
says where it came from, and the request id ties a support question ("it failed at 10:42") to
the exact log lines. Outside a request (jobs, tests) they are empty.
"""

from __future__ import annotations

import re
import secrets
from contextvars import ContextVar
from typing import Dict, Optional

_meta: ContextVar[Dict[str, Optional[str]]] = ContextVar("request_meta", default={})
_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


def new_request_id(incoming: Optional[str] = None) -> str:
    """Keep a well-formed id sent by the proxy, so its logs and ours match; otherwise make one."""
    if incoming and _SAFE_ID.match(incoming):
        return incoming
    return secrets.token_hex(8)


def set_meta(request_id: str, ip: Optional[str], user_agent: Optional[str]):
    return _meta.set({"request_id": request_id, "ip": (ip or "")[:64] or None,
                      "user_agent": " ".join((user_agent or "").split())[:200] or None})


def reset(token) -> None:  # type: ignore[no-untyped-def]
    _meta.reset(token)


def get() -> Dict[str, Optional[str]]:
    return _meta.get()
