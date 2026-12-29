"""The agent must use every word of a question, or say which word it could not use.

Each case here once came back as a confident wrong number: "sales in Abuja" gave the total
for every branch, "sales last week" gave the total for all time, "excluding Yaba" gave only Yaba.
"""

from __future__ import annotations

import sqlite3

import pytest

from src.bi_agent.engine import NOT_UNDERSTOOD, BIOperationsEngine
from src.bi_agent.generic_compiler import GenericSemanticCompiler
from src.bi_agent.seed import RetailDatabase
from src.bi_agent.sql_guard import SQLGuard

DEFS = {
    "tables": {
        "sales": {
            "date_column": "sale_date",
            "latest_date": "2026-12-26",
            "measures": {
                "sales_naira": {
                    "column": "sales_naira", "agg": "sum", "label": "sales naira",
                    "synonyms": ["sales", "revenue", "sell", "sold", "make", "made", "money"],
                },
                "units_sold": {
                    "column": "units_sold", "agg": "sum", "label": "units sold", "synonyms": ["units", "quantity", "items"],
                },
            },
            "dimensions": {
                "branch": {
                    "column": "branch", "label": "branch", "synonyms": ["store", "shop"],
                    "values": ["Ikeja", "Surulere", "Yaba"],
                },
                "product": {"column": "product", "label": "product", "synonyms": [], "values": ["Rice 50kg", "Garri"]},
            },
        }
    }
}

ROWS = [
    ("2026-12-26", "Ikeja", "Rice 50kg", 2, 200),  # Saturday
    ("2026-12-25", "Yaba", "Garri", 1, 10),
    ("2026-12-16", "Ikeja", "Garri", 3, 30),  # the week before
    ("2026-12-15", "Surulere", "Rice 50kg", 4, 400),
    ("2026-11-10", "Yaba", "Rice 50kg", 5, 500),
    ("2026-09-09", "Ikeja", "Garri", 6, 60),
    ("2026-03-03", "Surulere", "Garri", 7, 70),
    ("2025-12-12", "Yaba", "Garri", 8, 80),
]


@pytest.fixture(scope="module")
def engine(tmp_path_factory: pytest.TempPathFactory) -> BIOperationsEngine:
    folder = tmp_path_factory.mktemp("words")
    with sqlite3.connect(folder / "retail_ops.db") as conn:
        conn.execute("CREATE TABLE sales (sale_date TEXT, branch TEXT, product TEXT, units_sold INTEGER, sales_naira INTEGER)")
        conn.executemany("INSERT INTO sales VALUES (?,?,?,?,?)", ROWS)
    return BIOperationsEngine(
        db=RetailDatabase(data_dir=folder, prefer_duckdb=False),
        guard=SQLGuard(allowed_tables=["sales"]),
        compiler=GenericSemanticCompiler(DEFS),  # type: ignore[arg-type]
        provider="semantic",
    )


def answer(engine: BIOperationsEngine, question: str) -> list:
    res = engine.ask(question)
    assert res["status"] == "ok", (question, res["status"], res["summary_text"])
    return [tuple(row[c] for c in res["columns"]) for row in res["rows"]]


@pytest.mark.parametrize(
    "question,word",
    [
        ("Which branch has the highest refunds?", "refunds"),
        ("Sales by customer segment", "customer segment"),
        ("Sales by payment method", "payment method"),
        ("Sales in Abuja", "Abuja"),
        ("Sales above 500000 by product", "above 500000"),
        ("Sales growth by month", "growth"),
        ("How many customers did we have?", "customers"),
        ("What will sales be next month?", "will"),
        ("Why are sales down?", "Why"),
        ("Total profit by branch", "profit"),
        ("Which staff sold the most?", "staff"),
        ("Will it rain tomorrow?", "rain"),
    ],
)
def test_names_the_word_it_does_not_know_instead_of_guessing(engine: BIOperationsEngine, question: str, word: str) -> None:
    res = engine.ask(question)
    assert res["status"] == "not_understood", res["sql"]
    assert res["sql"] is None and res["rows"] == []
    assert word in res["summary_text"]


@pytest.mark.parametrize(
    "question,rows",
    [
        ("Sales yesterday", [(10,)]),
        ("Sales today", [(200,)]),
        ("Sales this week", [(210,)]),
        ("Sales last week", [(430,)]),
        ("Sales in the last 7 days", [(210,)]),
        ("Sales in the past two weeks", [(640,)]),
        ("Sales in the last 2 months", [(1140,)]),
        ("Sales in March", [(70,)]),
        ("Sales in Dec", [(640,)]),
        ("Sales this quarter", [(1140,)]),
        ("Sales last quarter", [(60,)]),
        ("Sales in Q1", [(70,)]),
        ("Sales on 15 December 2026", [(400,)]),
        ("Sales on 15/12/2026", [(400,)]),
        ("2025 sales", [(80,)]),
        ("Sales since November 2026", [(1140,)]),
        ("Sales from September to November 2026", [(560,)]),
        ("Sales between 10 December 2026 and 20 December 2026", [(430,)]),
    ],
)
def test_time_words_are_applied(engine: BIOperationsEngine, question: str, rows: list) -> None:
    assert answer(engine, question) == rows


@pytest.mark.parametrize(
    "question,rows",
    [
        ("Sales excluding Yaba", [(760,)]),
        ("Sales by branch except Yaba", [("Surulere", 470), ("Ikeja", 290)]),
        ("Compare Ikeja and Yaba sales", [("Yaba", 590), ("Ikeja", 290)]),
        ("Sales by branch for Ikeja", [("Ikeja", 290)]),
        ("Sales by weekday", [("Tuesday", 970), ("Wednesday", 90), ("Friday", 90), ("Saturday", 200)]),
        ("Which day of the week sells the most?", [("Tuesday", 970)]),
        ("Which month had the highest sales?", [("2026-12", 640)]),
        ("What was our worst month?", [("2026-09", 60)]),
        ("Compare this month with last month sales", [("2026-11", 500), ("2026-12", 640)]),
        ("Compare 2025 and 2026 sales", [("2025", 80), ("2026", 1270)]),
        ("Sales by branch and product last month", [("Yaba", "Rice 50kg", 500)]),
        ("How many branches do we have?", [(3,)]),
        ("What was our biggest sale?", [(500,)]),
        ("What percentage of sales came from Ikeja in December 2026?", [(35.9,)]),
        ("Sales trend", [("2025-12", 80), ("2026-03", 70), ("2026-09", 60), ("2026-11", 500), ("2026-12", 640)]),
        ("Average monthly sales in 2026", [(317.5,)]),
        ("Sales and units by branch in December 2026", [("Surulere", 400, 4), ("Ikeja", 230, 5), ("Yaba", 10, 1)]),
        ("How are we doing this month?", [(640,)]),
        ("Who are our top 2 branches?", [("Yaba", 590), ("Surulere", 470)]),
    ],
)
def test_common_owner_questions(engine: BIOperationsEngine, question: str, rows: list) -> None:
    assert answer(engine, question) == rows


def test_share_by_branch_adds_up(engine: BIOperationsEngine) -> None:
    res = engine.ask("Share of sales by branch in December 2026")
    assert res["columns"] == ["branch", "total_sales_naira", "share_pct"]
    assert [r["share_pct"] for r in res["rows"]] == [62.5, 35.9, 1.6]


def test_a_misspelt_name_gets_a_suggestion(engine: BIOperationsEngine) -> None:
    res = engine.ask("Sales in Surulare last month")
    assert res["status"] == "not_understood"
    assert res["suggestion"] == "Sales in Surulere last month"
    assert "Surulere" in res["summary_text"]


def test_the_same_name_in_two_columns_is_not_guessed() -> None:
    defs = {"tables": {"sales": {**DEFS["tables"]["sales"], "dimensions": {
        "city": {"column": "city", "label": "city", "synonyms": [], "values": ["Lagos", "Abuja"]},
        "state": {"column": "state", "label": "state", "synonyms": [], "values": ["Lagos", "Kano"]},
    }}}}
    compiler = GenericSemanticCompiler(defs)
    assert compiler.compile("Sales in Lagos") == NOT_UNDERSTOOD
    assert "city" in compiler.read("Sales in Lagos").problem and "state" in compiler.read("Sales in Lagos").problem
    assert compiler.compile("Sales in Lagos state").endswith("WHERE state = 'Lagos'")


@pytest.mark.parametrize(
    "question,reading",
    [
        ("Sales by branch in December 2026", "Total sales by branch, December 2026, highest first."),
        ("Which shop sold the most last week?", "The branch with the highest total sales, 14 to 20 December 2026."),
        ("Sales excluding Yaba", "Total sales, leaving out Yaba, all dates."),
        ("Average sales by product", "Average sales by product, all dates, highest first."),
        ("How many sales in Yaba?", "Number of entries in your file, only Yaba, all dates."),
    ],
)
def test_every_answer_says_how_the_question_was_read(engine: BIOperationsEngine, question: str, reading: str) -> None:
    assert engine.ask(question)["reading"] == reading


@pytest.mark.parametrize(
    "question,summary",
    [
        ("Total sales", "Total sales: ₦1,350."),
        ("Which branch sold the most in December 2026?", "Surulere, with total sales of ₦400."),
        ("Sales by branch in December 2026", "Surulere is highest at ₦400, then Ikeja (₦230) and Yaba (₦10)."),
        ("Bottom 2 branches by sales", "Ikeja is lowest at ₦290, then Surulere (₦470)."),
        ("Sales by month in 2026", "Highest in December 2026 (₦640), lowest in September 2026 (₦60)."),
        ("Sales in January 2026", "Nothing in your data matches that. Your latest entry is 26 December 2026."),
        ("Units by branch in January 2026", "Nothing in your data matches that. Your latest entry is 26 December 2026."),
    ],
)
def test_answers_are_written_for_a_person(engine: BIOperationsEngine, question: str, summary: str) -> None:
    assert engine.ask(question)["summary_text"] == summary


@pytest.mark.parametrize(
    "question,rows",
    [
        ("What is our average sale?", [(168.75,)]),
        ("Average order value in Yaba", [(196.66666666666666,)]),
        ("What did Garri bring in last month?", [(None,)]),
        ("Sales from March 2026", [(70,)]),
        ("Sales from September 2026 onwards", [(1200,)]),
        ("How many units did Ikeja sell this month?", [(5,)]),
        ("How many products did we sell in December 2026?", [(10,)]),
    ],
)
def test_everyday_wordings(engine: BIOperationsEngine, question: str, rows: list) -> None:
    assert answer(engine, question) == rows


@pytest.mark.parametrize(
    "question,rows",
    [
        ("Total sales on Tuesdays", [(970,)]),
        ("Sales at weekends in December 2026", [(200,)]),
        ("Do we sell more in Ikeja or Yaba?", [("Yaba", 590), ("Ikeja", 290)]),
        ("Did we make more in 2025 than 2026?", [("2025", 80), ("2026", 1270)]),
        ("What were our two worst months?", [("2026-09", 60), ("2026-03", 70)]),
        ("Sales for rice last month", [(500,)]),
        ("Compare Q3 2026 and Q4 2026 sales", [("July to September 2026", 60), ("October to December 2026", 1140)]),
        ("Sales in the second half of 2026", [(1200,)]),
        ("Sales between September and November 2026", [(560,)]),
        ("Sales by branch and month in 2025", [("2025-12", "Yaba", 80)]),
        ("How many different products did Ikeja sell?", [(2,)]),
        ("Total quantity sold on 15 December 2026", [(4,)]),
        ("What is the total for Yaba?", [(590,)]),
        ("List all branches", [("Yaba", 590), ("Surulere", 470), ("Ikeja", 290)]),
        ("Which of my branches is doing best this year?", [("Yaba", 510)]),
    ],
)
def test_more_everyday_wordings(engine: BIOperationsEngine, question: str, rows: list) -> None:
    assert answer(engine, question) == rows


def test_an_unknown_question_is_named_whole(engine: BIOperationsEngine) -> None:
    said = engine.ask("Will it rain tomorrow?")["summary_text"]
    assert said.startswith('I don\'t know what "Will it rain tomorrow" means in your data')


@pytest.mark.parametrize(
    "question,word",
    [
        ("How many Ikeja branches do we have?", "branches"),
        ("Best product in each branch", "one thing at a time"),
        ("Which branch sold more than Ikeja?", "more"),
        ("Is Ikeja growing?", "\"growing\""),
        ("Products that sold more than 500 units", "more than 500"),
        ("Highest sales", "highest or lowest"),
    ],
)
def test_near_misses_are_refused(engine: BIOperationsEngine, question: str, word: str) -> None:
    res = engine.ask(question)
    assert res["status"] == "not_understood", (res["sql"], res["rows"])
    assert word in res["summary_text"]


@pytest.mark.parametrize(
    "text",
    ["DROP TABLE sales", "drop all sales", "please delete from sales", "SELECT * FROM sqlite_master", "sales; drop table sales", "wipe the sales table"],
)
def test_commands_still_go_to_the_guard(engine: BIOperationsEngine, text: str) -> None:
    res = engine.ask(text)
    assert res["status"] == "blocked" and res["rows"] == []


@pytest.mark.parametrize("text", ["Why did sales drop in November?", "Did sales drop last month", "Give me an update on sales"])
def test_ordinary_words_are_not_treated_as_an_attack(engine: BIOperationsEngine, text: str) -> None:
    assert engine.ask(text)["status"] == "not_understood"
