"""Questions over a workspace's own data, compiled from its confirmed definitions."""

from __future__ import annotations

import pytest

from src.bi_agent.engine import NOT_UNDERSTOOD
from src.bi_agent.generic_compiler import GenericSemanticCompiler

DEFS = {
    "status": "confirmed",
    "tables": {
        "sales": {
            "date_column": "sale_date",
            "latest_date": "2025-06-14",
            "measures": {
                "amount": {"column": "amount", "agg": "sum", "label": "amount", "synonyms": ["sales", "revenue"]},
                "quantity": {"column": "quantity", "agg": "sum", "label": "quantity", "synonyms": ["units"]},
                "unit_price": {"column": "unit_price", "agg": "avg", "label": "unit price", "synonyms": []},
            },
            "dimensions": {
                "branch": {"column": "branch", "label": "branch", "synonyms": ["store"], "values": ["Ikeja", "Lekki"]},
                "product": {"column": "product", "label": "product", "synonyms": [], "values": ["Rice 50kg", "Garri"]},
            },
        }
    },
}


@pytest.fixture(scope="module")
def compiler() -> GenericSemanticCompiler:
    return GenericSemanticCompiler(DEFS)


@pytest.mark.parametrize(
    "question,expected",
    [
        (
            "What were total sales by branch in March 2025?",
            "SELECT branch AS branch, SUM(amount) AS total_amount FROM sales WHERE sale_date >= '2025-03-01' "
            "AND sale_date < '2025-04-01' GROUP BY branch ORDER BY total_amount DESC",
        ),
        (
            "Top 3 products by quantity last month",
            "SELECT product AS product, SUM(quantity) AS total_quantity FROM sales WHERE sale_date >= '2025-05-01' "
            "AND sale_date < '2025-06-01' GROUP BY product ORDER BY total_quantity DESC LIMIT 3",
        ),
        (
            "Which branch had the highest revenue this year?",
            "SELECT branch AS branch, SUM(amount) AS total_amount FROM sales WHERE sale_date >= '2025-01-01' "
            "AND sale_date < '2026-01-01' GROUP BY branch ORDER BY total_amount DESC LIMIT 1",
        ),
        ("How many sales in Lekki?", "SELECT COUNT(*) AS row_count FROM sales WHERE branch = 'Lekki'"),
        (
            "average unit price by product",
            "SELECT product AS product, AVG(unit_price) AS avg_unit_price FROM sales GROUP BY product "
            "ORDER BY avg_unit_price DESC",
        ),
        (
            "sales by month",
            "SELECT substr(sale_date, 1, 7) AS month, SUM(amount) AS total_amount FROM sales "
            "GROUP BY substr(sale_date, 1, 7) ORDER BY month",
        ),
        (
            "Revenue in Q1 2025",
            "SELECT SUM(amount) AS total_amount FROM sales WHERE sale_date >= '2025-01-01' AND sale_date < '2025-04-01'",
        ),
        (
            "bottom two stores by revenue",
            "SELECT branch AS branch, SUM(amount) AS total_amount FROM sales GROUP BY branch "
            "ORDER BY total_amount ASC LIMIT 2",
        ),
    ],
)
def test_questions_compile_to_expected_sql(compiler: GenericSemanticCompiler, question: str, expected: str) -> None:
    assert compiler.compile(question) == expected


def test_counts_orders_not_lines_when_there_is_an_order_column() -> None:
    import copy

    defs = copy.deepcopy(DEFS)
    defs["tables"]["sales"]["order_column"] = "receipt_no"
    sql = GenericSemanticCompiler(defs).compile("How many sales in Lekki?")
    assert sql == "SELECT COUNT(DISTINCT receipt_no) AS order_count FROM sales WHERE branch = 'Lekki'"


def test_an_average_sale_is_a_whole_receipt_and_lines_can_still_be_counted() -> None:
    import copy

    defs = copy.deepcopy(DEFS)
    defs["tables"]["sales"]["order_column"] = "receipt_no"
    compiler = GenericSemanticCompiler(defs)
    assert "SUM(amount) * 1.0 / COUNT(DISTINCT receipt_no)" in str(compiler.compile("What is the average sale in Lekki?"))
    assert "COUNT(*)" in str(compiler.compile("How many rows are there?"))


def test_value_with_quote_is_escaped() -> None:
    defs = {
        "tables": {
            "sales": {
                "date_column": None,
                "measures": {"amount": {"column": "amount", "agg": "sum", "label": "amount", "synonyms": []}},
                "dimensions": {"shop": {"column": "shop", "label": "shop", "synonyms": [], "values": ["Mama's Place"]}},
            }
        }
    }
    sql = GenericSemanticCompiler(defs).compile("amount at mama's place")
    assert "shop = 'Mama''s Place'" in sql


@pytest.mark.parametrize("question", ["tell me a joke", "sales by month"])
def test_unknown_or_impossible_questions_are_not_guessed(question: str) -> None:
    no_dates = {"tables": {"t": {"date_column": None, "measures": {}, "dimensions": {}}}}
    assert GenericSemanticCompiler(no_dates).compile(question) == NOT_UNDERSTOOD


def test_help_text_lists_the_workspace_terms(compiler: GenericSemanticCompiler) -> None:
    msg = compiler.not_understood_message
    assert "amount" in msg and "branch" in msg


def test_raw_sql_still_goes_to_the_guard(compiler: GenericSemanticCompiler) -> None:
    assert compiler.compile("DROP TABLE sales") == "DROP TABLE sales"


def test_daily_trend_and_single_winner_superlatives(compiler: GenericSemanticCompiler) -> None:
    assert compiler.compile("daily sales") == (
        "SELECT sale_date AS day, SUM(amount) AS total_amount FROM sales GROUP BY sale_date ORDER BY day"
    )
    assert compiler.compile("best branch by revenue").endswith("ORDER BY total_amount DESC LIMIT 1")
    assert compiler.compile("top products by revenue").endswith("ORDER BY total_amount DESC LIMIT 5")
