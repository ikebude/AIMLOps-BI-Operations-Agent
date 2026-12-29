"""Plain-English questions over a workspace's own data, driven by its confirmed definitions.

The retail compiler in engine.py knows one fixed schema. This compiler knows nothing in
advance: it reads the definitions the workspace owner confirmed (which columns are amounts,
which are categories, which is the date) and turns questions such as

    "total sales by branch in March 2025"
    "top 5 products by quantity last month"
    "how many orders in Lagos this year"

into one read-only SELECT. Anything it can't map with confidence returns NOT_UNDERSTOOD
instead of a guess. The SQL still goes through the SQL guard like every other query.

Relative periods ("this month", "last year") are measured from the latest date in the data,
not today's date, so a file of last year's sales still answers "last month" sensibly.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from src.bi_agent.engine import MONTH_MAP, NOT_UNDERSTOOD, SemanticPatternCompiler

AGG_SQL = {"sum": "SUM", "avg": "AVG", "min": "MIN", "max": "MAX"}
DEFAULT_TOP_N = 5
MAX_TOP_N = 100

_COUNT_WORDS = ("how many", "number of", "count of", "count ")
# "Best", "worst", "most" and the like name one winner unless a number is given.
_SUPERLATIVES = ("highest", "most", "best", "biggest", "largest", "lowest", "least", "worst", "smallest", "fewest")
_RANK_DESC = ("top", "highest", "most", "best", "biggest", "largest", "best selling", "best-selling")
_RANK_ASC = ("bottom", "lowest", "least", "worst", "smallest", "fewest")
# "How many sales" counts rows when the matched measure is a money amount, not a quantity.
_MONEY_HINTS = re.compile(r"amount|revenue|sales|value|price|cost|total|ngn|naira|usd|spend|paid")
_RANK_WORD = r"top|bottom|highest|lowest|best|worst|biggest|largest|smallest|least|most|fewest"
# Words that sit between a rank word and the thing ranked: "highest earning product".
_RANK_FILLERS = {"selling", "earning", "grossing", "performing", "paying", "value", "valued", "moving"}
_WORDS_TO_NUM = {"three": 3, "five": 5, "ten": 10, "two": 2, "four": 4, "six": 6, "seven": 7, "eight": 8, "nine": 9, "twenty": 20}


def _sql_str(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _phrase_in(phrase: str, text: str) -> bool:
    phrase = phrase.strip().lower()
    if not phrase:
        return False
    return re.search(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", text) is not None


def _names(entry: Dict[str, Any], key: str) -> List[str]:
    words = [key.replace("_", " "), str(entry.get("label", "")).lower()]
    words += [str(s).lower() for s in entry.get("synonyms", []) or []]
    words = [w.strip() for w in words if w and w.strip()]
    # Plurals too: "products" should find the "product" column.
    words += [_plural(w) for w in words]
    # Longest first so "unit price" wins over "price".
    return sorted(set(words), key=len, reverse=True)


def _plural(word: str) -> str:
    if word.endswith("s"):
        return word
    if word.endswith("y") and len(word) > 2 and word[-2] not in "aeiou":
        return word[:-1] + "ies"
    if word.endswith(("ch", "sh", "x")):
        return word + "es"
    return word + "s"


def _month_range(year: int, month: int) -> Tuple[str, str]:
    start = date(year, month, 1)
    end = date(year + (month == 12), (month % 12) + 1, 1)
    return start.isoformat(), end.isoformat()


def _shift_month(year: int, month: int, delta: int) -> Tuple[int, int]:
    idx = year * 12 + (month - 1) + delta
    return idx // 12, idx % 12 + 1


class GenericSemanticCompiler:
    """Compiles questions using a workspace's confirmed definitions (see datasets.py)."""

    def __init__(self, definitions: Dict[str, Any]) -> None:
        self.definitions = definitions
        self.tables: Dict[str, Dict[str, Any]] = definitions.get("tables", {}) or {}
        self.not_understood_message = self._build_help_text()

    # ---- help text ------------------------------------------------------------------------
    def _build_help_text(self) -> str:
        measures: List[str] = []
        dimensions: List[str] = []
        for t in self.tables.values():
            measures += [str(m.get("label") or k) for k, m in (t.get("measures") or {}).items()]
            dimensions += [str(d.get("label") or k) for k, d in (t.get("dimensions") or {}).items()]
        m_text = ", ".join(sorted(set(measures))[:12]) or "row counts"
        d_text = ", ".join(sorted(set(dimensions))[:12]) or "none yet"
        return (
            "I don't understand that question yet, so I haven't guessed. With your data I can answer "
            f"totals and averages of: {m_text}; broken down by: {d_text}; and by month or year. "
            "For example: \"Total sales by branch in March 2025\" or \"Top 5 products by quantity last month\"."
        )

    def llm_schema_text(self) -> str:
        """Describe the confirmed tables for an AI model that writes the SQL instead."""
        lines = [
            "You write one read-only SQLite SELECT query for a business's own data.",
            "Dates are text in YYYY-MM-DD form. Use only these tables and columns:",
        ]
        for table, t in self.tables.items():
            cols = []
            if t.get("date_column"):
                cols.append(f"{t['date_column']} (date, latest {t.get('latest_date')})")
            for key, m in (t.get("measures") or {}).items():
                words = ", ".join([m.get("label", key)] + list(m.get("synonyms", []))[:6])
                cols.append(f"{m['column']} (amount, usually {m.get('agg', 'sum')}; people say: {words})")
            for key, d in (t.get("dimensions") or {}).items():
                values = ", ".join(str(v) for v in (d.get("values") or [])[:12])
                words = ", ".join([d.get("label", key)] + list(d.get("synonyms", []))[:4])
                cols.append(f"{d['column']} (category; people say: {words}; values: {values})")
            lines.append(f"- {table}: " + "; ".join(cols))
        lines.append(
            "Measure 'this month', 'last month', 'this year' and 'last year' from the latest date, not today."
        )
        lines.append("Return ONLY the SQL, with no markdown fences or commentary.")
        return "\n".join(lines)

    # ---- matching --------------------------------------------------------------------------
    def _find(self, q: str, kind: str) -> List[Tuple[str, str, Dict[str, Any], int]]:
        """All (table, key, entry, match length) of a kind whose name appears in the question."""
        found = []
        for table, t in self.tables.items():
            for key, entry in (t.get(kind) or {}).items():
                for name in _names(entry, key):
                    if _phrase_in(name, q):
                        found.append((table, key, entry, len(name)))
                        break
        found.sort(key=lambda f: f[3], reverse=True)
        return found

    def _find_values(self, q: str, table: str) -> List[Tuple[str, str]]:
        """Dimension values named in the question, e.g. 'Lagos' -> (branch_city, 'Lagos')."""
        hits: List[Tuple[str, str, int]] = []
        for key, d in (self.tables[table].get("dimensions") or {}).items():
            for value in d.get("values", []) or []:
                text = str(value)
                if len(text) >= 2 and _phrase_in(text.lower(), q):
                    hits.append((d["column"], text, len(text)))
        hits.sort(key=lambda h: h[2], reverse=True)
        chosen: List[Tuple[str, str]] = []
        used_cols: set = set()
        for col, val, _ in hits:
            if col not in used_cols:
                chosen.append((col, val))
                used_cols.add(col)
        return chosen

    def _time_filter(self, q: str, latest: Optional[str]) -> Tuple[Optional[Tuple[str, str]], Optional[str]]:
        """Returns ((start, end) or None, a reason it failed or None)."""
        anchor: Optional[date] = None
        if latest:
            try:
                anchor = date.fromisoformat(latest[:10])
            except ValueError:
                anchor = None

        def need_anchor() -> Optional[str]:
            return None if anchor else "no dates in the data"

        if re.search(r"\blast month\b|\bprevious month\b", q):
            if need_anchor():
                return None, need_anchor()
            y, m = _shift_month(anchor.year, anchor.month, -1)  # type: ignore[union-attr]
            return _month_range(y, m), None
        if re.search(r"\bthis month\b|\blatest month\b", q):
            if need_anchor():
                return None, need_anchor()
            return _month_range(anchor.year, anchor.month), None  # type: ignore[union-attr]
        if re.search(r"\blast year\b|\bprevious year\b", q):
            if need_anchor():
                return None, need_anchor()
            y = anchor.year - 1  # type: ignore[union-attr]
            return (f"{y}-01-01", f"{y + 1}-01-01"), None
        if re.search(r"\bthis year\b", q):
            if need_anchor():
                return None, need_anchor()
            y = anchor.year  # type: ignore[union-attr]
            return (f"{y}-01-01", f"{y + 1}-01-01"), None

        m = re.search(r"\bq([1-4])\s*(?:of\s*)?((?:19|20)\d{2})\b", q)
        if m:
            quarter, year = int(m.group(1)), int(m.group(2))
            start_m = (quarter - 1) * 3 + 1
            end_y, end_m = _shift_month(year, start_m, 3)
            return (date(year, start_m, 1).isoformat(), date(end_y, end_m, 1).isoformat()), None

        month_names = "|".join(MONTH_MAP.keys())
        m = re.search(rf"\b({month_names})\s*,?\s*((?:19|20)\d{{2}})\b", q)
        if m:
            return _month_range(int(m.group(2)), int(MONTH_MAP[m.group(1)])), None

        m = re.search(r"\b(?:in|for|during|of)\s+((?:19|20)\d{2})\b", q)
        if m:
            y = int(m.group(1))
            return (f"{y}-01-01", f"{y + 1}-01-01"), None
        return None, None

    def _rank_target(self, q: str) -> Optional[Tuple[int, int, Tuple[str, str, Dict[str, Any]]]]:
        """(start, end, (table, key, entry)) of the dimension named right after a rank word."""
        number = r"(?:(?:\d{1,3}|" + "|".join(_WORDS_TO_NUM) + r")\s+)?"
        for m in re.finditer(rf"\b(?:{_RANK_WORD})\s+{number}", q):
            pos = m.end()
            # Skip "earning", "selling" and the like: "highest earning product".
            while True:
                word = re.match(r"([a-z]+)\s+", q[pos:])
                if word and word.group(1) in _RANK_FILLERS:
                    pos += word.end()
                    continue
                break
            best = None
            for table, t in self.tables.items():
                for key, entry in (t.get("dimensions") or {}).items():
                    for name in _names(entry, key):
                        if re.match(re.escape(name) + r"(?![a-z0-9])", q[pos:]):
                            if best is None or len(name) > best[1] - best[0]:
                                best = (pos, pos + len(name), (table, key, entry))
                            break
            if best:
                return best
        return None

    @staticmethod
    def _prefer_named_measure(q: str, measures: List[Tuple[str, str, Dict[str, Any], int]]) -> List[Tuple[str, str, Dict[str, Any], int]]:
        """'... by sales' or 'in terms of units' names the measure; put it first."""
        for lead in re.finditer(r"\b(?:by|in terms of|measured by|based on)\s+", q):
            rest = q[lead.end():]
            for item in measures:
                _, key, entry, _ = item
                if any(re.match(re.escape(n) + r"(?![a-z0-9])", rest) for n in _names(entry, key)):
                    return [item] + [x for x in measures if x is not item]
        return measures

    # ---- compile ---------------------------------------------------------------------------
    def compile(self, question: str) -> str:
        raw = SemanticPatternCompiler._detect_adversarial_or_raw_sql(question)
        if raw is not None:
            return raw
        if not self.tables:
            return NOT_UNDERSTOOD
        q = " ".join(question.strip().lower().replace("?", " ").split())

        # "Top 5 items by sales": the word after the rank (and its number) is what gets ranked,
        # so it can't also be the measure, even when "items" is a synonym for quantity.
        rank_target = self._rank_target(q)
        q_measures = q
        if rank_target:
            start, end, _ = rank_target
            q_measures = q[:start] + " " * (end - start) + q[end:]
        measures = self._prefer_named_measure(q, self._find(q_measures, "measures"))
        dimensions = self._find(q, "dimensions")
        wants_count = any(w in q for w in _COUNT_WORDS)

        # Choose the table: the one the strongest matched measure (or dimension) belongs to.
        if measures:
            table = measures[0][0]
        elif dimensions:
            table = dimensions[0][0]
        elif len(self.tables) == 1:
            table = next(iter(self.tables))
        else:
            return NOT_UNDERSTOOD
        t = self.tables[table]
        measures = [m for m in measures if m[0] == table]

        # Group by: "by X", "per X", "for each X", "across X", "which X", "what X".
        group_col: Optional[str] = None
        group_label: Optional[str] = None
        time_grain: Optional[str] = None
        if re.search(r"\b(by|per|each)\s+(day|date)\b|\bdaily\b|\bday by day\b", q):
            time_grain = "day"
        elif re.search(r"\b(by|per|each)\s+month\b|\bmonthly\b|\bmonth by month\b", q):
            time_grain = "month"
        elif re.search(r"\b(by|per|each)\s+year\b|\byearly\b|\bannual(ly)?\b", q):
            time_grain = "year"
        if rank_target and rank_target[2][0] == table:
            _, d_key, d_entry = rank_target[2]
            group_col, group_label = d_entry["column"], d_key
        for d_table, d_key, d_entry, _ in dimensions:
            if d_table != table or group_col:
                continue
            for name in _names(d_entry, d_key):
                if re.search(
                    r"\b(by|per|for each|each|across|which|what)\s+" + re.escape(name) + r"(?![a-z0-9])", q
                ):
                    group_col, group_label = d_entry["column"], d_key
                    break
            if group_col:
                break

        rank_dir: Optional[str] = None
        if any(_phrase_in(w, q) for w in _RANK_DESC):
            rank_dir = "DESC"
        elif any(_phrase_in(w, q) for w in _RANK_ASC):
            rank_dir = "ASC"
        top_n: Optional[int] = None
        m = re.search(rf"\b(?:{_RANK_WORD})\s+(\d{{1,3}}|" + "|".join(_WORDS_TO_NUM) + r")\b", q)
        if m:
            raw_n = m.group(1)
            top_n = int(raw_n) if raw_n.isdigit() else _WORDS_TO_NUM[raw_n]
            top_n = max(1, min(top_n, MAX_TOP_N))
        if rank_dir and group_col is None:
            # "Which branch had the highest sales" names the dimension after "which".
            for d_table, d_key, d_entry, _ in dimensions:
                if d_table == table:
                    group_col, group_label = d_entry["column"], d_key
                    break

        # "Top 3 branches" ranks by money when no measure is named.
        if not measures and not wants_count and rank_dir and group_col:
            table_measures = list((t.get("measures") or {}).items())
            money = [kv for kv in table_measures if _MONEY_HINTS.search(str(kv[1].get("column", "")))]
            if money or len(table_measures) == 1:
                key, entry = (money or table_measures)[0]
                measures = [(table, key, entry, 0)]

        # What to compute.
        money_measure = bool(measures) and bool(_MONEY_HINTS.search(str(measures[0][2].get("column", ""))))
        if measures and not (wants_count and money_measure):
            _, m_key, m_entry, _ = measures[0]
            agg = str(m_entry.get("agg", "sum")).lower()
            if agg not in AGG_SQL:
                return NOT_UNDERSTOOD
            if re.search(r"\baverage\b|\bavg\b|\bmean\b", q):
                agg = "avg"
            value_sql = f"{AGG_SQL[agg]}({m_entry['column']})"
            value_name = f"{agg}_{m_key}" if agg != "sum" else f"total_{m_key}"
        elif wants_count and t.get("order_column"):
            # One receipt with three lines is one sale.
            value_sql = f"COUNT(DISTINCT {t['order_column']})"
            value_name = "order_count"
        elif wants_count:
            value_sql = "COUNT(*)"
            value_name = "row_count"
        else:
            return NOT_UNDERSTOOD

        # Filters.
        where: List[str] = []
        date_col = t.get("date_column")
        period, period_problem = self._time_filter(q, t.get("latest_date"))
        if period_problem:
            return NOT_UNDERSTOOD
        if period:
            if not date_col:
                return NOT_UNDERSTOOD
            where.append(f"{date_col} >= {_sql_str(period[0])} AND {date_col} < {_sql_str(period[1])}")
        for col, val in self._find_values(q, table):
            if col == group_col:
                continue
            where.append(f"{col} = {_sql_str(val)}")
        if time_grain and not date_col:
            return NOT_UNDERSTOOD

        select: List[str] = []
        group: List[str] = []
        if time_grain == "day":
            select.append(f"{date_col} AS day")
            group.append(date_col)
        elif time_grain:
            width = 7 if time_grain == "month" else 4
            select.append(f"substr({date_col}, 1, {width}) AS {time_grain}")
            group.append(f"substr({date_col}, 1, {width})")
        if group_col:
            select.append(f"{group_col} AS {group_label}")
            group.append(group_col)
        select.append(f"{value_sql} AS {value_name}")

        sql = f"SELECT {', '.join(select)} FROM {table}"
        if where:
            sql += " WHERE " + " AND ".join(where)
        if group:
            sql += " GROUP BY " + ", ".join(group)
        if group_col and (rank_dir or top_n):
            sql += f" ORDER BY {value_name} {rank_dir or 'DESC'}"
            superlative = any(_phrase_in(w, q) for w in _SUPERLATIVES)
            n = top_n or (1 if superlative or re.search(r"\bwhich\b", q) else DEFAULT_TOP_N)
            sql += f" LIMIT {n}"
        elif time_grain:
            sql += f" ORDER BY {time_grain}"
        elif group_col:
            sql += f" ORDER BY {value_name} DESC"
        return sql
