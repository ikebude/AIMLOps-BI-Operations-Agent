"""Speed and load check: the real server, real HTTP, many questions at once.

Starts the API with uvicorn on a free local port (fresh temporary accounts and workspace data),
signs up one business, then:
  1. asks 40 questions one after another (how fast one person's answer comes back), and
  2. sends 200 questions from 8 callers at the same time (how it holds up under a small crowd).

Writes reports/load_check.json and exits non-zero if any request failed or the slowest 5% of
answers took longer than BI_AGENT_LOAD_P95_MS (default 2000 ms). The numbers come from a shared CI
machine, so read them as a trend, not as what a paid server will do.

Run: python -m src.bi_agent.load_check
"""

from __future__ import annotations

import json
import os
import socket
import statistics
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

QUESTIONS = [
    "What was the total revenue across all stores in 2025?",
    "Show monthly revenue in 2025.",
    "What was the total revenue in Lagos in 2025?",
    "Break down total revenue by channel in 2025.",
    "Show year-over-year revenue growth by city.",
    "What was the total revenue in Q4 2025?",
    "Top 5 stores by revenue in 2025",
    "Tell me a joke",  # not understood: shows the cost of a refusal
]

SEQUENTIAL = 40
CONCURRENT = 200
WORKERS = 8


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _post(url: str, body: Dict[str, Any], headers: Optional[Dict[str, str]] = None) -> Tuple[int, Dict[str, Any], float]:
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read() or b"{}")
            status = resp.status
    except urllib.error.HTTPError as exc:
        status, payload = exc.code, {}
    return status, payload, (time.perf_counter() - start) * 1000


def _pct(values: List[float], p: float) -> float:
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(p / 100 * len(ordered))) - 1))
    return round(ordered[idx], 1)


def _summary(latencies: List[float]) -> Dict[str, float]:
    return {
        "median_ms": round(statistics.median(latencies), 1),
        "p95_ms": _pct(latencies, 95),
        "max_ms": round(max(latencies), 1),
    }


def run() -> Dict[str, Any]:
    tmp = Path(tempfile.mkdtemp(prefix="bi-load-"))
    os.environ["BI_AGENT_CONTROL_DB"] = str(tmp / "control.db")
    os.environ["BI_AGENT_WORKSPACE_DIR"] = str(tmp / "workspaces")
    os.environ.pop("ANTHROPIC_API_KEY", None)  # measure the server, not an outside AI service
    # This check measures speed, so the per-minute limits are lifted for it.
    os.environ["BI_AGENT_ASK_PER_MINUTE_PER_IP"] = "100000"
    os.environ["BI_AGENT_ASK_PER_MINUTE_PER_WORKSPACE"] = "100000"

    import uvicorn

    from src.bi_agent.api import app
    from src.bi_agent.seed import seed_all

    seed_all()
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    base = f"http://127.0.0.1:{port}"
    try:
        status, body, _ = _post(
            f"{base}/v1/auth/signup",
            {"email": "load@example.com", "password": "speed check passphrase 1", "workspace_name": "Load"},
        )
        if status != 201:
            raise SystemExit(f"sign-up failed with {status}")
        headers = {"Authorization": f"Bearer {body['token']}", "X-Workspace-Id": body["workspace"]["id"]}

        # Warm-up: the first question builds the workspace's engine.
        _post(f"{base}/v1/ask", {"question": QUESTIONS[0]}, headers)

        seq: List[float] = []
        seq_errors = 0
        for i in range(SEQUENTIAL):
            status, _, ms = _post(f"{base}/v1/ask", {"question": QUESTIONS[i % len(QUESTIONS)]}, headers)
            seq.append(ms)
            seq_errors += status != 200

        def one(i: int) -> Tuple[int, float]:
            status, _, ms = _post(f"{base}/v1/ask", {"question": QUESTIONS[i % len(QUESTIONS)]}, headers)
            return status, ms

        started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            results = list(pool.map(one, range(CONCURRENT)))
        wall = time.perf_counter() - started
        con = [ms for _, ms in results]
        con_errors = sum(1 for status, _ in results if status != 200)
    finally:
        server.should_exit = True
        thread.join(timeout=10)

    return {
        "one_at_a_time": {"requests": SEQUENTIAL, "errors": seq_errors, **_summary(seq)},
        "at_the_same_time": {
            "requests": CONCURRENT,
            "callers": WORKERS,
            "errors": con_errors,
            "answers_per_second": round(CONCURRENT / wall, 1),
            **_summary(con),
        },
    }


def main() -> int:
    report = run()
    out = Path(__file__).resolve().parents[2] / "reports" / "load_check.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    budget = float(os.getenv("BI_AGENT_LOAD_P95_MS", "2000"))
    a, b = report["one_at_a_time"], report["at_the_same_time"]
    if a["errors"] or b["errors"]:
        print("Some requests failed.", file=sys.stderr)
        return 1
    if max(a["p95_ms"], b["p95_ms"]) > budget:
        print(f"Slowest 5% of answers took longer than {budget:.0f} ms.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
