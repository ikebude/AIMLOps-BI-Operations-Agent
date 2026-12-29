"""The demo shop answers must be right, and trick questions must not get a confident wrong number."""

from __future__ import annotations

import math
from typing import Any, Dict, List

import pytest

from src.bi_agent.demo_compiler import DemoCompiler
from src.bi_agent.engine import BIOperationsEngine
from src.bi_agent.evaluate import BENCHMARK_QUESTIONS, HELDOUT_QUESTIONS
from src.bi_agent.seed import RetailDatabase, seed_all


@pytest.fixture(scope="module")
def engine() -> BIOperationsEngine:
    seed_all()
    db = RetailDatabase(prefer_duckdb=False)
    return BIOperationsEngine(db=db, compiler=DemoCompiler(db), provider="semantic")  # type: ignore[arg-type]


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=1e-4, abs_tol=0.01)
    return str(a) == str(b)


def _agrees(got: List[Dict[str, Any]], expected: List[Dict[str, Any]]) -> bool:
    """Every row given is one of the expected rows, whichever columns were left out."""
    if len(got) != len(expected):
        return False
    left = [list(r.values()) for r in expected]
    for row in got:
        match = next((r for r in left if all(any(_same(v, w) for w in r) for v in row.values())), None)
        if match is None:
            return False
        left.remove(match)
    return True


@pytest.mark.parametrize("item", BENCHMARK_QUESTIONS + HELDOUT_QUESTIONS, ids=lambda i: i["id"])
def test_benchmark_question_is_right_or_refused(engine: BIOperationsEngine, item: Dict[str, Any]) -> None:
    res = engine.ask(item["question"])
    if res["status"] == "not_understood":
        assert item["id"] in REFUSED, res["summary_text"]
        return
    _, expected = engine.db.execute_query(engine.guard.validate(item["expected_sql"]).sanitized_sql)
    assert _agrees(res["rows"], expected), (res["sql"], res["rows"][:3], expected[:3])


# Honest gaps. A ratio of ratios, a correlation, "last year (2025)" when the data's last year is
# 2024, "what share was refunded", and two different things counted in one question.
REFUSED = {"Q41", "Q50", "H04", "H21", "H22"}


@pytest.mark.parametrize(
    "question,word",
    [
        ("Which product sold the most?", "product"),
        ("Sales in Kaduna", "Kaduna"),
        ("Sales by payment method", "payment method"),
        ("Revenue growth by month", "growth"),
        ("Sales above 1 million by store", "above 1 million"),
        ("Who is our best staff?", "staff"),
        ("Why did sales drop in November?", "Why"),
        ("Stock levels", "Stock levels"),
        ("How many customers do we have?", "customers"),
        ("Salary week profit by weather", "weather"),
        ("Tell me a joke", "joke"),
    ],
)
def test_trick_questions_are_refused_by_name(engine: BIOperationsEngine, question: str, word: str) -> None:
    res = engine.ask(question)
    assert res["status"] == "not_understood", (res["sql"], res["summary_text"])
    assert word in res["summary_text"]


def test_questions_that_used_to_be_wrong(engine: BIOperationsEngine) -> None:
    def total(question: str) -> float:
        res = engine.ask(question)
        assert res["status"] == "ok", (question, res["summary_text"])
        return res["rows"][0]["total_revenue_ngn"]

    everything, lagos = total("Total sales"), total("Revenue in Lagos")
    assert _same(total("Revenue excluding Lagos"), everything - lagos)
    december = total("Sales this month")
    assert 0 < total("Sales yesterday") < total("Sales last week") < december < everything
    both = engine.ask("Compare Lagos and Abuja revenue")["rows"]
    assert [r["city"] for r in both] == ["Lagos", "Abuja"]
    worst = engine.ask("What is our worst store?")
    assert worst["reading"] == "The store with the lowest total revenue, all dates."
    assert len(engine.ask("Top 5 stores by profit in 2025")["rows"]) == 5
    assert engine.ask("How many stores do we have?")["summary_text"] == "Number of stores: 10."
    assert engine.ask("How many staff do we have in Lagos?")["rows"][0]["number_of_staff"] > 0
