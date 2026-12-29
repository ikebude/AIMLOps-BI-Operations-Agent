"""Questions over the demo shop, read the same careful way as questions over someone's own data.

The demo is the first thing a new person tries, so it must not guess either. It is described
here in the same form as a workspace's confirmed definitions and read by the same compiler.
A handful of set-piece questions (salary weeks, year on year, price per square metre) need SQL
the general reader can't write; those go to the retail compiler in engine.py, but only when
every word is one it was tested with.
"""

from __future__ import annotations

import re
from typing import Any, Dict

from src.bi_agent.engine import NOT_UNDERSTOOD, SemanticPatternCompiler
from src.bi_agent.generic_compiler import GenericSemanticCompiler, Reading

_SALES = "daily_sales AS d JOIN stores AS s ON d.store_id = s.store_id"
_STAFF = "staff AS st JOIN stores AS s ON st.store_id = s.store_id"

_PLACES: Dict[str, Dict[str, Any]] = {
    "store": {"column": "s.store_name", "label": "store", "synonyms": ["branch", "shop", "outlet", "location"]},
    "city": {"column": "s.city", "label": "city", "synonyms": ["town"]},
    "region": {"column": "s.region", "label": "region", "synonyms": ["zone"]},
}

_TABLES: Dict[str, Dict[str, Any]] = {
    "daily_sales": {
        "source": _SALES,
        "date_column": "d.sale_date",
        # One row is a day's sales in one store and category, so "how many sales" means orders.
        "count_measure": "orders",
        "measures": {
            "revenue_ngn": {
                "column": "d.revenue_ngn", "agg": "sum", "label": "revenue",
                "synonyms": ["sales", "sell", "sold", "selling", "money", "takings", "turnover", "income", "make", "made", "earn", "earned", "gmv"],
            },
            "gross_margin_ngn": {
                "column": "d.gross_margin_ngn", "agg": "sum", "label": "gross margin", "synonyms": ["gross profit", "profit", "margin"],
            },
            "cogs_ngn": {
                "column": "d.cogs_ngn", "agg": "sum", "label": "cost of goods", "synonyms": ["cogs", "cost of goods sold", "cost", "goods"],
            },
            "returns_ngn": {
                "column": "d.returns_ngn", "agg": "sum", "label": "returns", "synonyms": ["refunds", "refund", "returned goods"],
            },
            "orders": {"column": "d.orders_count", "agg": "sum", "label": "orders", "synonyms": ["transactions", "order count", "orders count"]},
            "units": {"column": "d.units_sold", "agg": "sum", "label": "units", "synonyms": ["units sold", "quantity", "items", "items sold"]},
            "gross_margin_pct": {
                "column": "ratio", "agg": "ratio", "label": "gross margin percentage",
                "sql": "ROUND(100.0 * SUM(d.gross_margin_ngn) / NULLIF(SUM(d.revenue_ngn), 0), 2)",
                "synonyms": ["gross margin %", "margin percentage", "margin %", "profit margin", "gross margin rate", "margin rate"],
            },
            "return_rate": {
                "column": "ratio", "agg": "ratio", "label": "return rate",
                "sql": "ROUND(100.0 * SUM(d.returns_ngn) / NULLIF(SUM(d.revenue_ngn), 0), 2)", "synonyms": ["refund rate"],
            },
            "average_basket_ngn": {
                "column": "ratio", "agg": "ratio", "label": "average basket",
                "sql": "ROUND(SUM(d.revenue_ngn) / NULLIF(SUM(d.orders_count), 0), 2)",
                "synonyms": ["average basket size", "basket size", "average order value", "order value", "average order", "aov", "revenue per order", "basket value"],
            },
        },
        "dimensions": {
            **_PLACES,
            "category": {"column": "d.category", "label": "category", "synonyms": ["product category", "department"]},
            "channel": {"column": "d.channel", "label": "channel", "synonyms": ["sales channel"]},
        },
    },
    "staff": {
        "source": _STAFF,
        "only": "st.active = 1",
        "date_column": None,
        "row_words": ["staff", "employees", "employee", "workers", "headcount", "people"],
        "row_label": "staff",
        "measures": {
            "monthly_payroll_ngn": {
                "column": "st.monthly_salary_ngn", "agg": "sum", "label": "monthly payroll",
                "synonyms": ["payroll", "salary", "salaries", "wage bill", "wages", "monthly salary", "monthly wage bill"],
            },
        },
        "dimensions": {**_PLACES, "role": {"column": "st.role", "label": "role", "synonyms": ["job role", "job", "position"]}},
    },
    "products": {
        "source": "products AS p",
        "date_column": None,
        "row_words": [],
        "measures": {
            "unit_price_ngn": {"column": "p.unit_price_ngn", "agg": "avg", "label": "price", "synonyms": ["unit price", "selling price"]},
            "unit_cost_ngn": {"column": "p.unit_cost_ngn", "agg": "avg", "label": "unit cost", "synonyms": ["cost price"]},
        },
        "dimensions": {
            "product": {"column": "p.product_name", "label": "product", "synonyms": ["item", "product catalog", "catalog"]},
            "category": {"column": "p.category", "label": "category", "synonyms": ["product category"]},
        },
    },
}

# Subjects only the retail compiler can write SQL for, and every word it was tested with.
_SET_PIECES = re.compile(
    r"year-over-year|year over year|yoy|salary[- ]weeks?|off-week|festive|square met(?:er|re)|floor area|store format|"
    r"headcount and|staff member|product catalog|employees and"
)
_TESTED_WORDS = set(
    """
    a across all and area average basket between by catalog cheapest city cities category compare count
    did does do during each employees expensive festive floor for format from growth headcount how in is it job many member meter
    metre month monthly months most much non of off operate orders overall over over-year payroll per price product products q1 q2 q3 q4
    region revenue role s salary sell sales show size square staff stock stores store the there three to top total unit vs was we
    week weeks what which wage bill year yoy five 5 3 10 to december january february march april may june july august september
    october november on
    """.split()
)


class DemoCompiler(GenericSemanticCompiler):
    """Reads questions about the demo shop's stores, sales, staff and products."""

    def __init__(self, db: Any) -> None:
        tables: Dict[str, Dict[str, Any]] = {}
        for name, spec in _TABLES.items():
            table = {**spec, "measures": spec["measures"], "dimensions": {}}
            for key, d in spec["dimensions"].items():
                _, rows = db.execute_query(f"SELECT DISTINCT {d['column']} AS v FROM {spec['source']} ORDER BY 1")
                table["dimensions"][key] = {**d, "values": [r["v"] for r in rows]}
            if spec["date_column"]:
                _, rows = db.execute_query(f"SELECT MAX({spec['date_column']}) AS v FROM {spec['source']}")
                table["latest_date"] = str(rows[0]["v"])[:10]
            tables[name] = table
        super().__init__({"status": "confirmed", "tables": tables})
        self._retail = SemanticPatternCompiler()
        # The retail compiler's own prompt text describes all four tables to an AI model.
        self.llm_schema_text = None  # type: ignore[assignment]

    def _what_i_can_do(self) -> str:
        return (
            "This is the demo shop: ask about revenue, gross margin, orders, basket size, units, returns or payroll, "
            "by store, city, region, channel, category or month."
        )

    def read(self, question: str) -> Reading:
        q = question.lower()
        if _SET_PIECES.search(q):
            words = set(re.findall(r"[a-z]+\d?|\d{1,2}(?!\d)", re.sub(r"\b20\d\d(-\d\d)*\b", " ", q)))
            values = {
                w
                for t in self.tables.values()
                for d in t["dimensions"].values()
                for v in d["values"]
                for w in re.findall(r"[a-z]+", str(v).lower())
            }
            if words <= _TESTED_WORDS | values:
                sql = self._retail.compile(question)
                if sql.strip() != NOT_UNDERSTOOD:
                    return Reading(sql=sql)
        return super().read(question)
