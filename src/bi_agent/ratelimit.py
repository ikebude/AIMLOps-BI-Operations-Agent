"""Request limits per client, kept in memory.

A sliding window per key (an IP address, a workspace or an email). Old keys are pruned so
memory doesn't grow with every new visitor. Limits are per API process: run one process, or
move this to Redis before running several behind a load balancer.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from typing import Deque, Dict

from fastapi import HTTPException, Request


class SlidingWindowLimiter:
    def __init__(self, limit: int, window_seconds: float) -> None:
        self.limit = limit
        self.window = window_seconds
        self._hits: Dict[str, Deque[float]] = {}
        self._lock = threading.Lock()
        self._last_prune = time.monotonic()

    def _prune(self, now: float) -> None:
        if now - self._last_prune < self.window:
            return
        cutoff = now - self.window
        for key in [k for k, q in self._hits.items() if not q or q[-1] < cutoff]:
            del self._hits[key]
        self._last_prune = now

    def hit(self, key: str) -> float:
        """Record one request. Returns 0 if allowed, else seconds until the next is allowed."""
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            q = self._hits.setdefault(key, deque())
            cutoff = now - self.window
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= self.limit:
                return max(0.1, q[0] + self.window - now)
            q.append(now)
            return 0.0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


# Defaults suit a small business plan; tune with env vars.
AUTH_LIMIT = SlidingWindowLimiter(_int_env("BI_AGENT_AUTH_PER_MINUTE", 10), 60)
ASK_IP_LIMIT = SlidingWindowLimiter(_int_env("BI_AGENT_ASK_PER_MINUTE_PER_IP", 120), 60)
ASK_WORKSPACE_LIMIT = SlidingWindowLimiter(_int_env("BI_AGENT_ASK_PER_MINUTE_PER_WORKSPACE", 60), 60)
FEEDBACK_LIMIT = SlidingWindowLimiter(_int_env("BI_AGENT_FEEDBACK_PER_HOUR", 60), 3600)
UPLOAD_LIMIT = SlidingWindowLimiter(_int_env("BI_AGENT_UPLOADS_PER_HOUR", 60), 3600)


def client_ip(request: Request) -> str:
    """The caller's address. Behind a trusted reverse proxy, use the address it reports."""
    if os.getenv("BI_AGENT_TRUST_PROXY", "0") == "1":
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            # The proxy appends the real client last; earlier entries can be forged by the client.
            return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


def enforce(limiter: SlidingWindowLimiter, key: str) -> None:
    wait = limiter.hit(key)
    if wait:
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Please wait a moment and try again.",
            headers={"Retry-After": str(int(wait) + 1)},
        )


def reset_all() -> None:
    for limiter in (AUTH_LIMIT, ASK_IP_LIMIT, ASK_WORKSPACE_LIMIT, UPLOAD_LIMIT, FEEDBACK_LIMIT):
        limiter.reset()
