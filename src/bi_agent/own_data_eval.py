"""Benchmark for questions on a business's OWN data (the upload path, not the demo schema).

A seeded synthetic shop export goes through exactly what a customer's file goes through:
CSV parsing, type cleaning, the automatic draft of column meanings (with NO manual edits),
confirmation, and the generic compiler behind the SQL guard. Thirty everyday questions are
scored by comparing result values with hand-written reference SQL.

The question set was written and frozen before any compiler change it is used to measure
(see the commit history). It was written by the same author as the compiler, so treat the
score as a regression signal, not proof of how real users phrase things.

Run: python -m src.bi_agent.own_data_eval
"""

from __future__ import annotations

import json
import random
import sqlite3
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Tuple

from src.bi_agent import datasets
from src.bi_agent.engine import BIOperationsEngine
from src.bi_agent.generic_compiler import GenericSemanticCompiler
from src.bi_agent.seed import ROOT_DIR, RetailDatabase
from src.bi_agent.sql_guard import SQLGuard

TABLE = "shop_sales"
QUESTIONS_PATH = ROOT_DIR / "config" / "own_data_questions.json"
# Written after the stage 4 changes and NOT used to change the compiler: the honest number.
UNSEEN_PATH = ROOT_DIR / "config" / "own_data_questions_unseen.json"
# Round 2: the unseen set above was used to find round 2's fixes, so it is no longer unseen.
# These 20 were written after round 2's changes and are not used to change the compiler.
ROUND3_PATH = ROOT_DIR / "config" / "own_data_questions_round3.json"

PRODUCTS = [
    ("Garri", "Food", 2000),
    ("Rice 50kg", "Food", 85000),
    ("Indomie Carton", "Food", 9500),
    ("Coke 50cl", "Drinks", 400),
    ("Malt", "Drinks", 600),
    ("Bottled Water", "Drinks", 250),
    ("Detergent 1kg", "Household", 3200),
    ("Bathing Soap", "Household", 700),
]
BRANCHES = ["Ikeja", "Lekki", "Abuja", "Port Harcourt"]


def shop_csv(seed: int = 7) -> bytes:
    """A shop's sales export as owners send it: day-first dates, naira signs, commas."""
    rng = random.Random(seed)
    lines = ["Date,Branch,Product,Category,Qty,Amount (NGN),Customer Type"]
    day = date(2024, 1, 1)
    while day <= date(2025, 6, 30):
        for _ in range(rng.randint(3, 7)):
            name, category, price = rng.choice(PRODUCTS)
            qty = rng.randint(1, 12)
            customer = "Wholesale" if qty >= 9 else "Walk-in"
            amount = qty * price
            lines.append(
                f"{day.strftime('%d/%m/%Y')},{rng.choice(BRANCHES)},{name},{category},{qty},"
                f"\"₦{amount:,}\",{customer}"
            )
        day += timedelta(days=1)
    return ("\n".join(lines) + "\n").encode("utf-8")


def _values(rows: List[Tuple[Any, ...]]) -> List[Tuple[str, ...]]:
    def norm(v: Any) -> str:
        if isinstance(v, float):
            return f"{round(v, 2):.2f}"
        if isinstance(v, int):
            return f"{float(v):.2f}"
        return str(v)

    return sorted(tuple(norm(v) for v in r) for r in rows)


def build(workdir: Path) -> Tuple[BIOperationsEngine, Path, Dict[str, Any]]:
    db_file = workdir / "retail_ops.db"
    sqlite3.connect(db_file).close()
    frame = datasets.parse_upload(shop_csv(), "text/csv")
    typed, types = datasets.infer_types(frame)
    datasets.store_table(db_file, TABLE, typed, types)
    datasets.draft_after_upload(workdir, db_file, TABLE, types)
    defs = datasets.confirm_definitions(workdir)
    db = RetailDatabase(data_dir=workdir, prefer_duckdb=False)
    engine = BIOperationsEngine(
        db=db,
        guard=SQLGuard(allowed_tables=[TABLE]),
        compiler=GenericSemanticCompiler(defs),  # type: ignore[arg-type]
        provider="semantic",
    )
    return engine, db_file, defs


def run(output: Path | None = None, questions_path: Path = QUESTIONS_PATH) -> Dict[str, Any]:
    questions = json.loads(questions_path.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as tmp:
        engine, db_file, defs = build(Path(tmp))
        results = []
        with sqlite3.connect(db_file) as conn:
            for item in questions:
                expected = _values(conn.execute(item["reference_sql"]).fetchall())
                res = engine.ask(item["question"])
                got = _values([tuple(r[c] for c in res["columns"]) for r in res["rows"]]) if res["rows"] else []
                correct = res["status"] == "ok" and got == expected
                results.append(
                    {
                        "id": item["id"],
                        "question": item["question"],
                        "correct": correct,
                        "status": res["status"],
                        "sql": res["sql"],
                    }
                )
    correct = sum(r["correct"] for r in results)
    summary = {
        "questions_total": len(results),
        "questions_correct": correct,
        "accuracy_pct": round(100.0 * correct / len(results), 1),
        "draft_measures": sorted(defs["tables"][TABLE]["measures"]),
        "draft_dimensions": sorted(defs["tables"][TABLE]["dimensions"]),
        "results": results,
    }
    out = output or (ROOT_DIR / "reports" / "own_data_eval.json")
    out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


if __name__ == "__main__":
    for label, path, out in (
        ("Own-data questions (used while improving)", QUESTIONS_PATH, ROOT_DIR / "reports" / "own_data_eval.json"),
        ("Own-data questions (unseen in round 1, used in round 2)", UNSEEN_PATH, ROOT_DIR / "reports" / "own_data_eval_unseen.json"),
        ("Own-data questions (fresh, round 3)", ROUND3_PATH, ROOT_DIR / "reports" / "own_data_eval_round3.json"),
    ):
        s = run(output=out, questions_path=path)
        print(f"{label}: {s['questions_correct']}/{s['questions_total']} ({s['accuracy_pct']}%)")
        for r in s["results"]:
            if not r["correct"]:
                print(f"  miss {r['id']}: {r['question']!r} -> {r['status']}")
