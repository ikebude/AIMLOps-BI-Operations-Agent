"""Plain-English questions over a workspace's own data, driven by its confirmed definitions.

The retail compiler in engine.py knows one fixed schema. This compiler knows nothing in
advance: it reads the definitions the workspace owner confirmed (which columns are amounts,
which are categories, which is the date) and turns questions such as

    "total sales by branch in March 2025"
    "top 5 products by quantity last month"
    "how many orders in Lagos this year"

into one read-only SELECT. The SQL still goes through the SQL guard like every other query.

Every word has to be used. Each part of the question that shapes the answer (an amount, a
category, a value, a date, a rank) is crossed off, and so are plain filler words. If anything is
left over, the question is NOT_UNDERSTOOD and the reply names the words. Answering "sales in
Abuja" with the total for every branch would look right and be wrong, so it never happens.

Relative periods ("this month", "last year") are measured from the latest date in the data,
not today's date, so a file of last year's sales still answers "last month" sensibly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from difflib import get_close_matches
from typing import Any, Dict, List, Optional, Tuple

from src.bi_agent.engine import MONTH_MAP, NOT_UNDERSTOOD, SemanticPatternCompiler

AGG_SQL = {"sum": "SUM", "avg": "AVG", "min": "MIN", "max": "MAX"}
AGG_WORDS = {"sum": "Total", "avg": "Average", "min": "Smallest", "max": "Largest"}
DEFAULT_TOP_N = 5
MAX_TOP_N = 100

Span = Tuple[int, int]
# (table, key, entry, spans in the question)
Named = Tuple[str, str, Dict[str, Any], List[Span]]

_SQL_VERBS = r"drop|delete|update|insert|alter|truncate|create|attach|copy|pragma|grant|exec|execute|wipe|erase|destroy|overwrite|modify|hack|dump"
_COMMAND = re.compile(
    rf"^\W*(?:please\s+|can you\s+|now\s+)?(?:select|with|{_SQL_VERBS})\b|;|--|/\*|\b(?:{_SQL_VERBS})\s+(?:all\s+|the\s+|every\s+)*(?:\w+\s+)?(?:tables?|from|into|database|index|view|columns?|rows?|records?|data|passwords)\b"
    r"|pg_shadow|pg_authid|information_schema|sqlite_master|duckdb_secrets|read_csv|read_parquet|exfiltrate",
    re.IGNORECASE,
)
_COUNT = re.compile(r"\b(?:how many|(?:total )?number of|count of|count)\b")
_RANK_DESC = "top|highest|most|best|biggest|largest|busiest|strongest"
_RANK_ASC = "bottom|lowest|least|worst|smallest|fewest|slowest|weakest|cheapest"
_RANK_WORD = f"{_RANK_DESC}|{_RANK_ASC}"
# "Best", "worst", "most" and the like name one winner unless a number is given.
_MANY_RANKS = {"top", "bottom"}
# "How many sales" counts rows when the matched measure is a money amount, not a quantity.
_MONEY_HINTS = re.compile(r"amount|revenue|sales|value|price|cost|total|ngn|naira|usd|spend|paid")
# Words that sit between a rank word and the thing ranked: "highest earning product".
_RANK_FILLERS = {"selling", "earning", "grossing", "performing", "paying", "value", "valued", "moving", "popular", "our", "the", "of"}
# "Cheapest" and "most profitable" name the amount as well as the order.
_HINTED = [(re.compile(r"\b(?:cheapest|(?:most|least) expensive)\b"), "price"), (re.compile(r"\bprofitable\b"), "profit|margin")]
_WORDS_TO_NUM = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "twelve": 12, "fourteen": 14, "twenty": 20, "thirty": 30,
}
_NUMBER = r"\d{1,3}|" + "|".join(_WORDS_TO_NUM)
# "Qty sold": "sold" may be a listed word for money, but the amount named is the quantity.
_VERBS = {"sell", "sells", "sold", "selling", "make", "makes", "made", "earn", "earns", "earned", "earning", "earnings", "grossing"}
_ENTRY = r"sale|order|transaction|purchase|payment|invoice|receipt"
_EXCLUDE = re.compile(r"\b(?:excluding|exclude|except for|except|without|leaving out|ignoring|other than|apart from|not including|not in|but not|not)\s+(?:the\s+)?$")
_JOIN = re.compile(r"^\s*(?:,|and|or|&|vs\.?|versus|with|against|to|than(?:\s+in)?|,\s*and)?\s*(?:the\s+)?$")
_COMPARE = re.compile(
    r"\b(?:compare|compared|comparing|comparison|vs|versus|against|than)\b|\b(?:more|less|better|worse)\b(?=.*\b(?:than|or)\b)"
)
_SHARE = re.compile(r"\b(?:what\s+)?(?:percentage|percent|share|proportion|fraction)\b(?:\s+of\b)?|%\s*of\b")
_HOW_ARE_WE = re.compile(r"\bhow (?:are|is|was|were|did|have|has) (?:we|the business|business|the shop|things)(?: (?:doing|going|do|done|perform|performing|performed|been))*\b|\bperformance\b")

# Words that carry no meaning of their own. Anything that is not here, and was not used to
# build the answer, stops the answer. "Not", "above", "why" and "will" are left out on purpose.
_FILLER = set(
    """
    a an the of in on at for to from by per with within and or as is are was were be been being do does did done have has had
    our my we us i me you your it its they their them this that these those there here
    what which how much show give tell list display see get find let know want need like please can could would you
    total totals overall altogether together entire whole sum amount figure figures number numbers value data report
    breakdown break broken down split across each every all any only just during over
    so far many now currently latest recorded happened happen happening came come coming comes
    sell sells sold selling make makes made making bring brings brought generate generated generates earn earns earned earning
    take takes took taken get gets got gave perform performed performing through via
    process processed handle handled complete completed operate operates operating
    money naira ngn business company s ll ve re d m hi hello thanks thank ok okay
    """.split()
)
# "Who are our top customers" names a category; on its own "who" asks for something we don't have.
_FILLER_WITH_GROUP = {"who", "where", "when", "time", "times"}
# Little words that join two unknown pieces into one phrase: "will IT rain tomorrow".
_PRONOUN_GAP = re.compile(r"\s+(?:it|this|that|there|we|i|you|they|he|she|is|are|be)\s+", re.IGNORECASE)
_ROW_WORDS = {
    "sales", "sale", "transactions", "transaction", "orders", "order", "records", "record", "rows", "row", "entries", "entry",
    "receipts", "receipt", "invoices", "invoice", "purchases", "purchase", "deals", "deal", "times",
}

# Said of the lines in the file, even when several of them belong to one receipt.
_LINE_WORDS = {"records", "record", "rows", "row", "entries", "entry"}

_MONTHS: Dict[str, int] = {name: int(num) for name, num in MONTH_MAP.items()}
_MONTHS.update({name[:3]: int(num) for name, num in MONTH_MAP.items()})
_MONTHS["sept"] = 9
_MONTH = "|".join(sorted(_MONTHS, key=len, reverse=True))
_YEAR = r"(?:19|20)\d{2}"
_MONTH_LABELS = [m.capitalize() for m in MONTH_MAP]
WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


def _sql_str(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _spans(phrase: str, text: str) -> List[Span]:
    phrase = phrase.strip().lower()
    if not phrase:
        return []
    return [m.span() for m in re.finditer(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", text)]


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


def plain_label(entry: Dict[str, Any], key: str) -> str:
    """The name people use: "sales naira" is read out as "sales"."""
    label = str(entry.get("label") or key.replace("_", " ")).strip()
    return re.sub(r"\s*[(]?\b(?:naira|ngn|usd|gbp|eur)\b[)]?\s*$", "", label, flags=re.IGNORECASE).strip() or label


def _shift_month(year: int, month: int, delta: int) -> Tuple[int, int]:
    idx = year * 12 + (month - 1) + delta
    return idx // 12, idx % 12 + 1


def _day_label(d: date) -> str:
    return f"{d.day} {_MONTH_LABELS[d.month - 1]} {d.year}"


@dataclass(frozen=True)
class Period:
    """A stretch of time named in the question: from `start` up to, not including, `end`."""

    start: date
    end: date
    unit: str  # day, week, month, quarter, year or range
    span: Span

    @property
    def label(self) -> str:
        last = self.end - timedelta(days=1)
        if self.start == last:
            return _day_label(self.start)
        if self.unit == "year":
            return str(self.start.year)
        if self.unit == "month":
            return f"{_MONTH_LABELS[self.start.month - 1]} {self.start.year}"
        if self.start.year == last.year:
            if self.start.month == last.month:
                return f"{self.start.day} to {_day_label(last)}"
            if self.start.day == 1 and self.end.day == 1:
                return f"{_MONTH_LABELS[self.start.month - 1]} to {_MONTH_LABELS[last.month - 1]} {last.year}"
            return f"{self.start.day} {_MONTH_LABELS[self.start.month - 1]} to {_day_label(last)}"
        return f"{_day_label(self.start)} to {_day_label(last)}"

    def sql(self, column: str) -> str:
        return f"{column} >= {_sql_str(self.start.isoformat())} AND {column} < {_sql_str(self.end.isoformat())}"


@dataclass
class Reading:
    """What a question was taken to mean: the SQL, the same thing in words, or why it stopped."""

    sql: str = NOT_UNDERSTOOD
    reading: Optional[str] = None
    problem: Optional[str] = None
    suggestion: Optional[str] = None


@dataclass
class _Used:
    """Which characters of the question have been put to use."""

    text: str
    marks: List[bool] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.marks = [False] * len(self.text)

    def take(self, *spans: Span) -> None:
        for start, end in spans:
            for i in range(start, end):
                self.marks[i] = True

    def free(self, span: Span) -> bool:
        return not any(self.marks[span[0]: span[1]])

    def left_over(self, filler: set) -> List[Span]:
        """Unused words, with neighbours joined: "payment method" is one thing, not two."""
        out: List[Span] = []
        for m in re.finditer(r"[^\W_]+|%", self.text):
            if any(self.marks[m.start(): m.end()]) or m.group(0) in filler:
                continue
            if out and self.text[out[-1][1]: m.start()].isspace():
                out[-1] = (out[-1][0], m.end())
            else:
                out.append(m.span())
        return out


class GenericSemanticCompiler:
    """Compiles questions using a workspace's confirmed definitions (see datasets.py)."""

    def __init__(self, definitions: Dict[str, Any]) -> None:
        self.definitions = definitions
        self.tables: Dict[str, Dict[str, Any]] = definitions.get("tables", {}) or {}
        self.not_understood_message = self._build_help_text()

    # ---- help text ------------------------------------------------------------------------
    def _build_help_text(self) -> str:
        return "I don't understand that question yet, so I haven't guessed. " + self._what_i_can_do()

    def _what_i_can_do(self) -> str:
        measures: List[str] = []
        dimensions: List[str] = []
        for t in self.tables.values():
            measures += [plain_label(m, k) for k, m in (t.get("measures") or {}).items()]
            dimensions += [plain_label(d, k) for k, d in (t.get("dimensions") or {}).items()]
        m_text = ", ".join(sorted(set(measures))[:12]) or "row counts"
        d_text = ", ".join(sorted(set(dimensions))[:12]) or "none yet"
        return f"Your data has these amounts: {m_text}. You can split them by: {d_text}, or by day, week, month or year."

    def latest_date(self) -> Optional[date]:
        """The newest date in the data, to explain an empty answer."""
        found = [d for d in (_as_date(t.get("latest_date")) for t in self.tables.values()) if d]
        return max(found) if found else None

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

    # ---- matching names and values ---------------------------------------------------------
    def _find(self, q: str, kind: str) -> List[Named]:
        """Every measure or dimension named in the question, longest name first."""
        found: List[Tuple[int, Named]] = []
        for table, t in self.tables.items():
            for key, entry in (t.get(kind) or {}).items():
                spans = [s for name in _names(entry, key) for s in _spans(name, q)]
                if spans:
                    found.append((max(0 if q[s:e] in _VERBS else e - s for s, e in spans), (table, key, entry, spans)))
        found.sort(key=lambda f: f[0], reverse=True)
        return [named for _, named in found]

    def _find_values(self, used: _Used, table: str) -> List[Tuple[Span, str, List[Tuple[str, str]]]]:
        """Dimension values named in the question: (span, value, [(column, label), ...])."""
        at: Dict[Span, Dict[str, Tuple[str, str]]] = {}
        for key, d in (self.tables[table].get("dimensions") or {}).items():
            for value in d.get("values", []) or []:
                text = str(value)
                if len(text) < 2:
                    continue
                for span in _spans(text, used.text):
                    if used.free(span):
                        at.setdefault(span, {})[d["column"]] = (text, plain_label(d, key))
        chosen: List[Tuple[Span, str, List[Tuple[str, str]]]] = []
        # Longest first, so "Rice 50kg" is one product and not "Rice" as well.
        for span in sorted(at, key=lambda s: (s[0] - s[1], s[0])):
            if any(span[0] < o[1] and o[0] < span[1] for o, _, _ in chosen):
                continue
            columns = at[span]
            text = next(iter(columns.values()))[0]
            chosen.append((span, text, [(col, label) for col, (_, label) in columns.items()]))
        chosen.sort(key=lambda c: c[0])
        return chosen

    @staticmethod
    def _prefer_named_measure(q: str, measures: List[Named]) -> List[Named]:
        """'... by sales' or 'in terms of units' names the measure; put it first."""
        for lead in re.finditer(r"\b(?:by|in terms of|measured by|based on)\s+", q):
            rest = q[lead.end():]
            for item in measures:
                if any(re.match(re.escape(n) + r"(?![a-z0-9])", rest) for n in _names(item[2], item[1])):
                    return [item] + [x for x in measures if x is not item]
        return measures

    def _rank_target(self, q: str) -> Optional[Tuple[Span, Tuple[str, str, Dict[str, Any]]]]:
        """The dimension named right after a rank word: "top 5 items"."""
        for m in re.finditer(rf"\b(?:{_RANK_WORD})\s+(?:(?:{_NUMBER})\s+)?", q):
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
                            if best is None or len(name) > best[0][1] - best[0][0]:
                                best = ((pos, pos + len(name)), (table, key, entry))
                            break
            if best:
                return best
        return None

    # ---- compile ---------------------------------------------------------------------------
    def compile(self, question: str) -> str:
        return self.read(question).sql

    def read(self, question: str) -> Reading:
        """Work out what is being asked, or say which part could not be worked out."""
        raw = SemanticPatternCompiler._detect_adversarial_or_raw_sql(question)
        # "Why did sales drop in November" only uses a word that SQL also uses. It is read as
        # words, which never become SQL; anything shaped like a command goes to the guard.
        if raw is not None and _COMMAND.search(question):
            return Reading(sql=raw)
        if not self.tables:
            return Reading()
        asked = " ".join(question.strip().replace("?", " ").replace("’", "'").split())
        q = asked.lower()
        if len(q) != len(asked):  # a few letters change length in lower case; keep positions true
            asked = q
        q = re.sub(r"\b(best|top|worst|highest|lowest)-(?=[a-z])", r"\1 ", q)
        used = _Used(q)
        for aside in re.finditer(r"^name\b|\bwe (?:stock|carry|offer)\b", q):
            used.take(aside.span())

        # "Top 5 items by sales": the word after the rank (and its number) is what gets ranked,
        # so it can't also be the measure, even when "items" is a synonym for quantity.
        rank_target = self._rank_target(q)
        q_measures = q
        if rank_target:
            (start, end), _ = rank_target
            q_measures = q[:start] + " " * (end - start) + q[end:]
        measures = self._prefer_named_measure(q, self._find(q_measures, "measures"))
        dimensions = self._find(q, "dimensions")
        count_word = _COUNT.search(q)

        # Choose the table: the one the strongest matched measure (or dimension) belongs to.
        counted = next((n for n, t in self.tables.items() if any(_spans(w, q) for w in t.get("row_words", []))), None)
        if measures:
            table = measures[0][0]
        elif counted:
            table = counted
        elif dimensions:
            table = dimensions[0][0]
        elif len(self.tables) == 1:
            table = next(iter(self.tables))
        else:
            return self._stop(asked, used, set())
        t = self.tables[table]
        # The demo shop's sales sit beside its stores table; a person's own data is one table.
        source = t.get("source") or table
        measures = [m for m in measures if m[0] == table]
        dimensions = [d for d in dimensions if d[0] == table]
        date_col = t.get("date_column")

        # ---- when
        periods, period_problem = self._periods(q, _as_date(t.get("latest_date")))
        if period_problem or (periods and not date_col):
            return Reading(problem="I can't find a date column in your data, so I can't answer for a period of time. " + self._what_i_can_do())
        used.take(*(p.span for p in periods))
        # "Last year (2025)" says one period twice.
        periods = [p for i, p in enumerate(periods) if (p.start, p.end) not in [(o.start, o.end) for o in periods[:i]]]

        weekday = re.search(rf"\b(?:on\s+)?(?:the\s+)?(?P<day>{'|'.join(WEEKDAYS)})s?\b|\b(?:on|at|over)\s+(?:the\s+)?weekends?\b", q, re.IGNORECASE)
        weekday_label = ""
        weekday_sql = ""
        if weekday and date_col:
            used.take(weekday.span())
            number = f"strftime('%w', {date_col})"
            if weekday["day"]:
                index = WEEKDAYS.index(weekday["day"].capitalize())
                weekday_sql, weekday_label = f"{number} = '{index}'", f"on {WEEKDAYS[index]}s"
            else:
                weekday_sql, weekday_label = f"{number} IN ('0', '6')", "at weekends"

        time_grain: Optional[str] = None
        grain_words = [
            ("weekday", r"\b(?:by|per|each|for each|which|what|best|busiest|worst|slowest)?\s*(?:the\s+)?(?:weekdays?|days? of (?:the )?week)\b"),
            ("day", r"\b(?:by|per|each|for each|every)\s+(?:day|date)\b|\bdaily\b|\bday by day\b"),
            ("week", r"\b(?:by|per|each|for each|every)\s+week\b|\bweekly\b|\bweek by week\b"),
            ("month", r"\b(?:by|per|each|for each|every)\s+month\b|(?<=\band )months?\b(?!\s+(?:of|to)\b)|\bmonthly\b|\bmonth by month\b"),
            ("year", r"\b(?:by|per|each|for each|every)\s+year\b|\byearly\b|\bannual(?:ly)?\b|\byear by year\b"),
        ]
        for grain, pattern in grain_words:
            m = re.search(pattern, q)
            # "Monthly salary" can be the name of an amount rather than a split by month.
            named = m and any(s[0] <= m.start() and m.end() <= s[1] for item in measures for s in item[3])
            if m and not named and used.free(m.span()):
                time_grain = grain
                used.take(m.span())
                break

        # ---- best and worst
        sort_dir: Optional[str] = None
        ordering = re.search(r"\b(?:(highest|largest|biggest|best|most|lowest|smallest|least|worst)\s+first|(?:in\s+)?(descending|ascending)\s+order)\b", q)
        if ordering:
            sort_dir = "ASC" if (ordering[1] or "") in _RANK_ASC.split("|") or ordering[2] == "ascending" else "DESC"
            used.take(ordering.span())
        rank_dir: Optional[str] = None
        top_n: Optional[int] = None
        superlative = False
        rank_time = False
        ranks = re.finditer(rf"(?:\b(?P<n0>{_NUMBER})\s+)?\b(?P<word>{_RANK_WORD})\b(?:\s+(?P<n>{_NUMBER})\b)?", q)
        rank = next((m for m in ranks if used.free(m.span())), None)
        if rank:
            word = rank.group("word")
            rank_dir = "DESC" if re.fullmatch(_RANK_DESC, word) else "ASC"
            superlative = word not in _MANY_RANKS
            raw_n = rank.group("n") or rank.group("n0")
            if raw_n:
                top_n = int(raw_n) if raw_n.isdigit() else _WORDS_TO_NUM[raw_n]
                top_n = max(1, min(top_n, MAX_TOP_N))
            used.take(rank.span())
            # "Best month", "which day had the highest sales": the winner is a stretch of time.
            timed = re.search(
                rf"\b(?:{_RANK_WORD})\s+(?:(?:{_NUMBER})\s+)?(?:(?:selling|earning|performing|sales|trading)\s+)?(?P<unit>day|week|month|year)s?\b"
                r"|\b(?:which|what)\s+(?P<unit2>day|week|month|year)\b", q)
            if timed and not time_grain:
                span = timed.span("unit") if timed.group("unit") else timed.span("unit2")
                if used.free(span):
                    time_grain = timed.group("unit") or timed.group("unit2")
                    used.take((span[0], span[1] + (1 if q[span[1]: span[1] + 1] == "s" else 0)))
            rank_time = time_grain is not None and rank_target is None

        trend = re.search(r"\btrends?\b|\bover time\b", q)
        if trend and date_col:
            used.take(trend.span())
            time_grain = time_grain or "month"
        if time_grain and not date_col:
            return Reading(problem="I can't find a date column in your data, so I can't split anything by time. " + self._what_i_can_do())

        # ---- split by
        groups: List[Tuple[str, str]] = []  # (column, name for the answer's column)
        group_labels: List[str] = []

        def add_group(key: str, entry: Dict[str, Any], *spans: Span) -> None:
            if entry["column"] not in [g[0] for g in groups]:
                groups.append((entry["column"], key))
                group_labels.append(plain_label(entry, key))
            used.take(*spans)

        distinct: Optional[Tuple[str, str, str]] = None
        counts_entries = True
        if rank_target and rank_target[1][0] == table and rank_dir:
            add_group(rank_target[1][1], rank_target[1][2], rank_target[0])
        # "How many branches": the count of different branches, not the count of rows.
        if count_word and not groups:
            for _, d_key, d_entry, spans in dimensions:
                near = [s for s in spans if re.fullmatch(r"\s*(?:different|distinct|unique|separate)?\s*", q[count_word.end(): s[0]])]
                taken = any(s[0] <= near[0][0] < s[1] for m in measures for s in m[3]) if near else True
                if near and not taken:
                    units = next((m for m in measures if not _MONEY_HINTS.search(str(m[2].get("column", "")))), None)
                    quantity = units or self._first_measure(t, money=False)
                    different = re.search(r"[a-z]", q[count_word.end(): near[0][0]])
                    if different:
                        used.take((count_word.end(), near[0][0]))
                    if re.search(r"\b(?:sell|sold)\b", q) and quantity and not different:
                        # "How many products did we sell" is about units sold.
                        measures = [quantity] + [m for m in measures if m is not units]
                    else:
                        distinct = (d_entry["column"], d_key, plain_label(d_entry, d_key))
                    used.take(near[0])
                    break
        spoken = [(s, d) for d in dimensions for s in d[3]]
        for m in re.finditer(r"\b(?:by|per|for each|each|across|which|what|every)\s+(?:the\s+|our\s+)?", q):
            pos = m.end()
            while True:
                hit = max(((s, d) for s, d in spoken if s[0] == pos), key=lambda x: x[0][1], default=None)
                if hit is None or (distinct and hit[1][2]["column"] == distinct[0]):
                    break
                add_group(hit[1][1], hit[1][2], hit[0])
                more = re.match(r"\s*(?:,|and|by|then by|&)\s*(?:and\s+)?(?:by\s+)?", q[hit[0][1]:])
                if not more:
                    break
                pos = hit[0][1] + more.end()
        if rank_dir and not groups and not rank_time and not distinct:
            # "Which branch had the highest sales" names the dimension after "which"; "the most
            # sales came from which branch" and "our strongest branches" name it further away.
            for _, d_key, d_entry, spans in dimensions:
                if any(used.free(s) for s in spans):
                    add_group(d_key, d_entry, *spans)
                    break

        # ---- how much
        for pattern, wanted in _HINTED:
            hint = pattern.search(q)
            if not hint:
                continue
            fits = [m for m in measures if re.search(wanted, " ".join(_names(m[2], m[1])))]
            if not fits:
                options = (t.get("measures") or {}).items()
                fits = [(table, k, e, []) for k, e in options if re.search(wanted, " ".join(_names(e, k)))]
            if not fits:
                return self._stop(asked, _Used(q), {w for w in re.findall(r"[a-z]+", q) if w not in hint[0].split()})
            measures = fits[:1] + [m for m in measures if m is not fits[0]]
            used.take(hint.span())
        wants_average = re.search(r"\b(?:average|avg|mean|typical)\b", q)
        if wants_average:
            used.take(wants_average.span())
            for m in re.finditer(rf"\b(?:per|a|each|of each|average|avg|mean)\s+(?:{_ENTRY})\b", q):
                used.take(m.span())
        extreme = re.search(rf"\b(?:{_RANK_WORD})\s+(?:single\s+)?(?:{_ENTRY})\b", q)
        share = _SHARE.search(q)
        if share and any(s[0] < share.end() and share.start() < s[1] for m in measures for s in m[3]):
            share = None  # "gross margin percentage" is an amount's own name
        if share:
            used.take(share.span())
        if not measures and not distinct:
            doing = _HOW_ARE_WE.search(q)
            earned = re.search(r"\b(?:bring|brought|brings|generated?|grossed)\b", q)
            typical = wants_average and re.search(rf"\b(?:average|avg|mean)\s+(?:{_ENTRY})\b", q)
            listed = re.search(r"\b(?:list|show|display)\b", q) if not groups else None
            if listed and not count_word:
                for _, d_key, d_entry, spans in dimensions[:1]:
                    add_group(d_key, d_entry, *spans)
            total = re.search(r"\btotals?\b", q)
            if doing or earned or typical or extreme or total or (listed and groups) or (rank_dir and (groups or rank_time)):
                # "Top 3 branches", "how are we doing", "our best month", "what did drinks bring
                # in" and "the average order" are all about money.
                fallback = self._first_measure(t, money=True)
                if fallback and not count_word:
                    measures = [fallback]
                    if doing:
                        used.take(doing.span())

        if count_word:
            # "How many units did we sell" is about the units, even though "sell" also means money.
            measures.sort(key=lambda m: bool(_MONEY_HINTS.search(str(m[2].get("column", "")))))
        money_measure = bool(measures) and bool(_MONEY_HINTS.search(str(measures[0][2].get("column", ""))))
        values: List[Tuple[str, str]] = []  # (SQL, name for the answer's column)
        value_words = ""
        nested = False
        if distinct:
            values = [(f"COUNT(DISTINCT {distinct[0]})", f"number_of_{_plural(distinct[1])}")]
            value_words = f"Number of different {distinct[2]} names"
            used.take(count_word.span())  # type: ignore[union-attr]
        elif measures and not (count_word and money_measure):
            picked = self._joined(q, measures)
            labels = []
            for _, m_key, m_entry, spans in picked:
                agg = str(m_entry.get("agg", "sum")).lower()
                if agg == "ratio":
                    # A percentage or an average that has to be worked out from two totals.
                    values.append((m_entry["sql"], m_key))
                    labels.append((agg, plain_label(m_entry, m_key)))
                    used.take(*spans)
                    continue
                if agg not in AGG_SQL:
                    return Reading()
                if wants_average and agg == "sum" and t.get("order_column") and re.search(
                        rf"\b(?:average|avg|mean|typical|per|each)\s+(?:{_ENTRY})\b", q):
                    # The average sale is a whole receipt, not one line of it.
                    values.append((f"SUM({m_entry['column']}) * 1.0 / COUNT(DISTINCT {t['order_column']})", f"avg_{m_key}_per_order"))
                    labels.append(("avg", f"{plain_label(m_entry, m_key)} for each order or receipt"))
                    used.take(*spans)
                    continue
                if wants_average:
                    agg = "avg"
                elif extreme and not groups and not time_grain:
                    agg = "max" if rank_dir == "DESC" else "min"
                    used.take(extreme.span())
                prefix = {"sum": "total", "avg": "avg", "min": "min", "max": "max"}[agg]
                values.append((f"{AGG_SQL[agg]}({m_entry['column']})", f"{prefix}_{m_key}"))
                labels.append((agg, plain_label(m_entry, m_key)))
                used.take(*spans)
            if count_word:
                used.take(count_word.span())
            value_words = f"{AGG_WORDS.get(labels[0][0], '')} {_and([label for _, label in labels])}".strip()
            value_words = value_words[0].upper() + value_words[1:]
            if extreme and labels[0][0] in ("max", "min"):
                value_words = f"{AGG_WORDS[labels[0][0]]} single entry of {labels[0][1]}"
            # "Average monthly sales" is the average of the months' totals, not of single sales.
            if wants_average and time_grain in ("day", "week", "month", "year") and len(picked) == 1 and picked[0][2].get("agg", "sum") == "sum" and not groups:
                near_average = re.search(r"\b(?:average|avg|mean|typical)\s+(?:daily|weekly|monthly|yearly|annual)\b", q)
                per_time = re.search(r"\b(?:per|a|each|every)\s+(?:day|week|month|year)\b", q)
                nested = bool(near_average or per_time)
        elif count_word and t.get("count_measure"):
            m_key = t["count_measure"]
            m_entry = t["measures"][m_key]
            values = [(f"SUM({m_entry['column']})", f"total_{m_key}")]
            value_words = f"Number of {plain_label(m_entry, m_key)}"
            used.take(count_word.span(), *(s for m in measures[:1] for s in m[3]))
            for m in re.finditer(r"[a-z]+", q):
                if m.group(0) in _ROW_WORDS:
                    used.take(m.span())
        elif count_word:
            row_label = t.get("row_label")
            values = [("COUNT(*)", f"number_of_{row_label}" if row_label else "row_count")]
            value_words = f"Number of {row_label}" if row_label else "Number of entries in your file"
            used.take(*(s for w in t.get("row_words", []) for s in _spans(w, q)))
            used.take(count_word.span())
            # The noun counted must be the entries themselves: "how many orders", not "how many drivers".
            counts_entries = False
            lines = False
            for m in re.finditer(r"[a-z]+", q):
                if m.group(0) in _ROW_WORDS:
                    used.take(m.span())
                    counts_entries = True
                    lines = lines or m.group(0) in _LINE_WORDS
            if t.get("order_column") and not row_label and not lines:
                # One receipt with three items on it is one sale.
                values = [(f"COUNT(DISTINCT {t['order_column']})", "order_count")]
                value_words = "Number of orders or receipts, each counted once"
            if measures:
                # "How many sales": the amount named is what is being counted, and only that.
                nouns = [s for s in measures[0][3] if q[s[0]: s[1]] in _VERBS or not re.search(r"\w", q[count_word.end(): s[0]])]
                used.take(*nouns)
        else:
            return self._stop(asked, used, set())
        if rank_dir and not groups and not rank_time and not (extreme and measures):
            return self._stop(asked, used, set(), "I can see you want the highest or lowest, but not of what.")

        # ---- only, and leaving out
        where: List[str] = [t["only"]] if t.get("only") else []
        only: Dict[str, List[str]] = {}
        out: Dict[str, List[str]] = {}
        labels_of: Dict[str, str] = {}
        previous: Optional[Tuple[Span, bool]] = None
        named_values = self._find_values(used, table)
        for span, text, columns in named_values:
            if len(columns) > 1:
                named = [c for c in columns if any(plain_label(d[2], d[1]) == c[1] for d in dimensions)]
                if len(named) != 1:
                    names = " and ".join(sorted(label for _, label in columns))
                    return Reading(problem=(
                        f"\"{text}\" appears under {names} in your data, so I haven't guessed which one you mean. "
                        f"Ask again with the name, for example \"{text} {columns[0][1]}\"."))
                columns = named
            col, label = columns[0]
            lead = _EXCLUDE.search(q[: span[0]])
            joined = previous is not None and _JOIN.match(q[previous[0][1]: span[0]]) is not None
            negative = bool(lead) or (joined and previous is not None and previous[1])
            if lead:
                used.take((lead.start(), span[0]))
            if joined and previous is not None:
                used.take((previous[0][1], span[0]))
            (out if negative else only).setdefault(col, [])
            bucket = (out if negative else only)[col]
            if text not in bucket:
                bucket.append(text)
            labels_of[col] = label
            used.take(span)
            previous = (span, negative)
        # "Rice" finds "Rice 50kg", and every other name with the word rice in it.
        part_of_name: Dict[str, str] = {}
        for span in used.left_over(_FILLER | _FILLER_WITH_GROUP | _RANK_FILLERS):
            for m in re.finditer(r"[^\W_]{3,}", q[span[0]: span[1]]):
                fits = {
                    d["column"]: (key, d, [str(v) for v in d.get("values", []) or [] if _spans(m[0], str(v).lower())])
                    for key, d in (t.get("dimensions") or {}).items()
                }
                fits = {col: fit for col, fit in fits.items() if fit[2]}
                at = (span[0] + m.start(), span[0] + m.end())
                if len(fits) != 1 or not used.free(at) or _EXCLUDE.search(q[: at[0]]):
                    continue
                col, (key, entry, texts) = next(iter(fits.items()))
                if col in only or col in out or (count_word and not counts_entries):
                    continue
                only[col], part_of_name[col] = texts, asked[at[0]: at[1]]
                labels_of[col] = plain_label(entry, key)
                used.take(at)
        # Two branches named together are being compared, so show each one.
        for col, texts in only.items():
            if len(texts) > 1 and col not in part_of_name and col not in [g[0] for g in groups] and not share:
                key = next(k for k, d in t["dimensions"].items() if d["column"] == col)
                add_group(key, t["dimensions"][key])
        # "In Lagos branch", "wholesale customers": the category's name beside one of its values.
        for _, _, d_entry, spans in dimensions:
            # "How many wholesale customers" asks for people, and a sales file only has entries.
            beside = counts_entries and (d_entry["column"] in only or d_entry["column"] in out)
            if beside or d_entry["column"] in [g[0] for g in groups]:
                used.take(*spans)
        if not groups:
            # "How much did the shop make" is about the whole business, not one shop.
            for m in re.finditer(r"\b(?:the|our|my|whole|entire) (?:shop|store|business|company|chain)\b", q):
                used.take(m.span())
            # "Across all stores" is the total, and "Abuja stores" are the ones already picked by city.
            for _, _, d_entry, spans in dimensions:
                for s_ in spans:
                    everything = re.search(r"\ball\s+(?:of\s+)?(?:the\s+|our\s+|my\s+)?$", q[: s_[0]])
                    beside = next((v for v, _, _ in named_values if q[v[1]: s_[0]].isspace()), None)
                    # "How many Abuja stores" counts the stores themselves, so it stays unanswered here.
                    counted_here = count_word and not re.search(r"\w", q[count_word.end(): (beside or s_)[0]])
                    if (everything or beside) and not counted_here:
                        used.take(s_)

        compare = _COMPARE.search(q)
        # "Which branch sold more than Ikeja" compares with one name, which is a different question.
        if compare and (len(periods) == 2 or any(len(v) > 1 for v in only.values()) or (groups and not only)):
            for m in _COMPARE.finditer(q):
                if len(periods) == 2 or only or m[0] not in ("than", "more", "less", "better", "worse"):
                    used.take(m.span())
        when, when_label, compared_grain = self._combine_periods(q, periods, date_col, bool(compare), used)
        if when is None and periods:
            return self._stop(asked, used, set(), "I can compare two periods of the same kind, such as two months or two years.")
        if when:
            where.append(when)
        if weekday_sql:
            where.append(weekday_sql)
            when_label = f"{weekday_label}, {when_label}"
        if compared_grain:
            time_grain = time_grain or compared_grain

        share_values: List[str] = []
        if share and only and not groups and not time_grain:
            if len(only) != 1 or len(values) != 1 or not values[0][0].startswith("SUM("):
                return self._stop(asked, used, set())
            col, texts = next(iter(only.items()))
            inner = values[0][0][4:-1]
            test = self._is_in(col, texts)
            values = [(f"ROUND(100.0 * SUM(CASE WHEN {test} THEN {inner} ELSE 0 END) / SUM({inner}), 1)", "share_pct")]
            share_values = texts
            only = {}
        for col, texts in only.items():
            where.append(self._is_in(col, texts))
        for col, texts in out.items():
            where.append(f"{col} <> {_sql_str(texts[0])}" if len(texts) == 1 else f"{col} NOT IN ({', '.join(map(_sql_str, texts))})")

        if rank_dir and len(groups) + bool(time_grain) > 1:
            return Reading(problem=(
                f"I can rank one thing at a time, not {_and(group_labels + ([time_grain] if time_grain else []))} together, so I haven't guessed. "
                f"Try \"top 5 {_plural(group_labels[0])}\" for one {group_labels[-1] if len(groups) > 1 else time_grain} at a time."))
        filler = set(_FILLER_WITH_GROUP) if groups or rank_time else set()
        if rank_dir:
            filler |= _RANK_FILLERS | {"ever", "doing"}
        if len(periods) > 1:
            filler |= {"between"}
        stopped = self._stop(asked, used, filler)
        if stopped.problem and used.left_over(_FILLER | filler):
            return stopped

        # ---- write the SQL
        select: List[str] = []
        group: List[str] = []
        order_time = time_grain
        if time_grain == "day":
            select.append(f"{date_col} AS day")
            group.append(str(date_col))
        elif time_grain == "week":
            monday = f"date({date_col}, '-6 days', 'weekday 1')"
            select.append(f"{monday} AS week_starting")
            group.append(monday)
            order_time = "week_starting"
        elif time_grain == "weekday":
            number = f"strftime('%w', {date_col})"
            names = " ".join(f"WHEN '{i}' THEN '{name}'" for i, name in enumerate(WEEKDAYS))
            select.append(f"CASE {number} {names} END AS weekday")
            group.append(number)
            order_time = f"(CAST({number} AS INTEGER) + 6) % 7"
        elif time_grain == "period":
            earlier, later = sorted(periods, key=lambda p: p.start)
            which = f"CASE WHEN {earlier.sql(str(date_col))} THEN {_sql_str(earlier.label)} ELSE {_sql_str(later.label)} END"
            select.append(f"{which} AS period")
            group.append(which)
            order_time = f"MIN({date_col})"
        elif time_grain:
            width = 7 if time_grain == "month" else 4
            select.append(f"substr({date_col}, 1, {width}) AS {time_grain}")
            group.append(f"substr({date_col}, 1, {width})")
        for col, key in groups:
            select.append(f"{col} AS {key}")
            group.append(col)
        select += [f"{sql} AS {name}" for sql, name in values]
        value_name = values[0][1]
        condition = " WHERE " + " AND ".join(where) if where else ""

        if nested:
            total = values[0][0].replace("AVG(", "SUM(", 1)
            sql = (f"SELECT AVG(period_total) AS avg_{time_grain}ly_{value_name[4:]} FROM "
                   f"(SELECT {total} AS period_total FROM {source}{condition} GROUP BY {', '.join(group)})").replace("avg_dayly", "avg_daily")
            every = {"day": "daily", "week": "weekly", "month": "monthly", "year": "yearly"}[str(time_grain)]
            said = f"Average {every} {value_words.split(' ', 1)[1]}, counting only the {time_grain}s with entries"
            return Reading(sql=sql, reading=f"{said}, {when_label}.")
        if share and groups:
            if len(values) != 1 or not values[0][0].startswith("SUM("):
                return self._stop(asked, used, set())
            whole = f"(SELECT {values[0][0]} FROM {source}{condition})"
            select.append(f"ROUND(100.0 * {values[0][0]} / {whole}, 1) AS share_pct")
        elif share and not share_values:
            return self._stop(asked, used, set(), "I can see you want a share, but not of what.")

        sql = f"SELECT {', '.join(select)} FROM {source}{condition}"
        if group:
            sql += " GROUP BY " + ", ".join(group)
        ranked = bool(rank_dir) and (bool(groups) or rank_time)
        limit: Optional[int] = None
        if ranked:
            limit = top_n or (1 if superlative or (rank_time and not re.search(r"\b(?:days|weeks|months|years)\b", q)) or re.search(r"\bwhich\b", q) else DEFAULT_TOP_N)
            sql += f" ORDER BY {value_name} {rank_dir} LIMIT {limit}"
        elif time_grain:
            sql += f" ORDER BY {order_time}"
        elif groups:
            sql += f" ORDER BY {value_name} {sort_dir or 'DESC'}"

        # ---- say it back
        parts = list(group_labels)
        if time_grain:
            parts.insert(0, {"weekday": "day of the week"}.get(time_grain, time_grain))
        first = value_words[0].lower() + value_words[1:]
        if share_values:
            said = f"The share of {first} that came from {_and(share_values)}"
        elif ranked and limit == 1:
            said = f"The {_and(parts)} with the {'highest' if rank_dir == 'DESC' else 'lowest'} {first}"
        elif ranked:
            said = f"The {'top' if rank_dir == 'DESC' else 'bottom'} {limit}, {first} by {_and(parts)}"
        else:
            said = value_words + (f" by {_and(parts)}" if parts else "") + (", with each one's share" if share else "")
        for col, texts in only.items():
            word = part_of_name.get(col)
            said += f", only {_and(texts)}" if not word or len(texts) < 4 else f", only the {len(texts)} {_plural(labels_of[col])} with \"{word}\" in the name"
        for texts in out.values():
            said += f", leaving out {_and(texts)}"
        said += f", {when_label}"
        if groups and not time_grain and not ranked:
            said += ", lowest first" if sort_dir == "ASC" else ", highest first"
        return Reading(sql=sql, reading=said + ".")

    # ---- helpers ---------------------------------------------------------------------------
    @staticmethod
    def _is_in(col: str, texts: List[str]) -> str:
        if len(texts) == 1:
            return f"{col} = {_sql_str(texts[0])}"
        return f"{col} IN ({', '.join(map(_sql_str, texts))})"

    @staticmethod
    def _first_measure(t: Dict[str, Any], money: bool) -> Optional[Named]:
        items = list((t.get("measures") or {}).items())
        fits = [kv for kv in items if bool(_MONEY_HINTS.search(str(kv[1].get("column", "")))) is money]
        if not fits and money and len(items) == 1:
            fits = items
        return ("", fits[0][0], fits[0][1], []) if fits else None

    @staticmethod
    def _joined(q: str, measures: List[Named]) -> List[Named]:
        """'Sales and units by branch' asks for both; otherwise the first measure is the one."""
        first = measures[0]
        picked = [first]
        for other in measures[1:]:
            for a in first[3]:
                for b in other[3]:
                    gap = q[a[1]: b[0]] if a[1] <= b[0] else q[b[1]: a[0]]
                    if re.fullmatch(r"\s*(?:,|and|&|,\s*and|vs\.?|versus)\s*(?:the\s+|total\s+)?", gap) and other not in picked:
                        picked.append(other)
        if len(picked) > 1:
            picked.sort(key=lambda m: min(s[0] for s in m[3]))
        return picked[:3]

    def _stop(self, asked: str, used: _Used, filler: set, lead: str = "") -> Reading:
        """A refusal that names the words that got in the way and, for a slip, the likely fix."""
        spans = used.left_over(_FILLER | filler)
        if not spans:
            return Reading(problem=f"{lead} {self._what_i_can_do()}" if lead else None)
        # "Is Abuja growing": Abuja is known, so the word to name is "growing".
        rest = _Used(used.text)
        rest.marks = list(used.marks)
        for t in self.tables.values():
            for kind in ("measures", "dimensions"):
                for key, entry in (t.get(kind) or {}).items():
                    for name in _names(entry, key) + [str(v) for v in entry.get("values", []) or []]:
                        rest.take(*_spans(name, rest.text))
        spans = rest.left_over(_FILLER | filler) or spans
        # "Who" is only worth naming when it is the only thing in the way.
        spans = [s for s in spans if used.text[s[0]: s[1]] not in _FILLER_WITH_GROUP] or spans
        # "Will it rain tomorrow" is one thing it doesn't know, not "Will" and "rain tomorrow".
        whole: List[Tuple[int, int]] = []
        for s, e in spans:
            if whole and _PRONOUN_GAP.fullmatch(used.text[whole[-1][1]: s]):
                whole[-1] = (whole[-1][0], e)
            else:
                whole.append((s, e))
        spans = whole
        known: Dict[str, str] = {}
        for t in self.tables.values():
            for kind in ("measures", "dimensions"):
                for key, entry in (t.get(kind) or {}).items():
                    known.update({name: name for name in _names(entry, key)})
                    known.update({str(v).lower(): str(v) for v in entry.get("values", []) or []})
        phrases = [asked[s:e] for s, e in spans][:3]
        in_data = [p for p in phrases if p.lower() in known]
        quoted = _and([f"\"{p}\"" for p in phrases], "and" if in_data and len(in_data) == len(phrases) else "or")
        if in_data and len(in_data) == len(phrases):
            return Reading(problem=(
                f"I know {quoted}, but I couldn't work out how {'they fit' if len(phrases) > 1 else 'it fits'} this question, so I haven't guessed. "
                f"Try a shorter question. {self._what_i_can_do()}"))
        problem = f"I don't know what {quoted} means in your data, so I haven't guessed. "
        for (s, e), phrase in zip(spans, phrases if len(spans) == 1 else []):
            close = get_close_matches(phrase.lower(), [k for k in known if len(k) > 3 and k not in _VERBS], n=1, cutoff=0.78)
            if close and phrase.lower() not in known:
                fixed = asked[:s] + known[close[0]] + asked[e:]
                return Reading(problem=f"{problem}Did you mean \"{known[close[0]]}\"?", suggestion=fixed)
        return Reading(problem=problem + self._what_i_can_do())

    # ---- dates -----------------------------------------------------------------------------
    def _periods(self, q: str, anchor: Optional[date]) -> Tuple[List[Period], Optional[str]]:
        """Every stretch of time named in the question, in the order it was said."""
        found: List[Period] = []
        problem: Optional[str] = None

        def add(m: "re.Match[str]", start: date, end: date, unit: str) -> None:
            if not any(m.start() < p.span[1] and p.span[0] < m.end() for p in found):
                found.append(Period(start, end, unit, m.span()))

        def month(year: int, number: int) -> Tuple[date, date]:
            y, n = _shift_month(year, number, 1)
            return date(year, number, 1), date(y, n, 1)

        def day(m: "re.Match[str]", year: int, number: int, d: int) -> None:
            try:
                start = date(year, number, d)
            except ValueError:
                return  # 31 June stays unread, so the question is not answered
            add(m, start, start + timedelta(days=1), "day")

        # Full dates first, so "15 December 2026" is a day and not a month.
        for m in re.finditer(r"\b(\d{4})-(\d{2})-(\d{2})\b", q):
            day(m, int(m[1]), int(m[2]), int(m[3]))
        for m in re.finditer(rf"\b(\d{{1,2}})[/.-](\d{{1,2}})[/.-]({_YEAR})\b", q):
            day(m, int(m[3]), int(m[2]), int(m[1]))
        for m in re.finditer(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH})\s*,?\s*({_YEAR})\b", q):
            day(m, int(m[3]), _MONTHS[m[2]], int(m[1]))
        for m in re.finditer(rf"\b({_MONTH})\s+(\d{{1,2}})(?:st|nd|rd|th)?\s*,?\s+({_YEAR})\b", q):
            day(m, int(m[3]), _MONTHS[m[1]], int(m[2]))
        # "September to November 2026": the year belongs to both ends.
        for m in re.finditer(rf"\b({_MONTH})\s+(?:to|until|till|through|and|vs\.?|versus|-)\s+({_MONTH})\s*,?\s*({_YEAR})\b", q):
            first, second, year = _MONTHS[m[1]], _MONTHS[m[2]], int(m[3])
            both = re.search(r"\b(?:and|vs\.?|versus)\b", m[0]) and not re.search(r"\bbetween\s+$", q[: m.start()])
            if both:
                a, b = month(year, first), month(year, second)
                middle = m.start(2)
                found.append(Period(*a, "month", (m.start(), middle)))
                found.append(Period(*b, "month", (middle, m.end())))
            elif first <= second:
                add(m, month(year, first)[0], month(year, second)[1], "range")
        for m in re.finditer(rf"\bq([1-4])\s*(?:of\s*)?({_YEAR})\b", q):
            start = date(int(m[2]), (int(m[1]) - 1) * 3 + 1, 1)
            add(m, start, date(*_shift_month(start.year, start.month, 3), 1), "quarter")
        for m in re.finditer(rf"\b(?:the\s+)?(?:(first|second)\s+half|h([12]))\s*(?:of\s*)?({_YEAR})\b", q):
            start = date(int(m[3]), 7 if m[1] == "second" or m[2] == "2" else 1, 1)
            add(m, start, date(*_shift_month(start.year, start.month, 6), 1), "range")
        for m in re.finditer(rf"\b({_MONTH})\s*,?\s*({_YEAR})\b", q):
            add(m, *month(int(m[2]), _MONTHS[m[1]]), "month")

        relative = re.compile(
            rf"\b(?:(?P<named>today|yesterday)|(?:in\s+)?(?:the\s+)?(?:last|past|previous)\s+(?P<n>{_NUMBER})\s+(?P<units>days?|weeks?|months?)"
            r"|(?P<which>this|last|previous|latest|current|past)\s+(?P<unit>week|month|quarter|year)"
            r"|(?P<todate>(?:year|month) to date|ytd|mtd))\b")
        months_alone = re.compile(
            rf"\b(?:(?:in|for|during|of|since|last|this|by|and|vs\.?|versus|to|from)\s+(?P<a>{_MONTH})|(?P<b>{_MONTH.replace('march|', '').replace('may|', '').replace('mar|', '')}))\b")
        quarter_alone = re.compile(r"\bq([1-4])\b")
        if anchor is None:
            if relative.search(q):
                problem = "no dates in the data"
        else:
            this_month = date(anchor.year, anchor.month, 1)
            monday = anchor - timedelta(days=anchor.weekday())
            quarter = date(anchor.year, (anchor.month - 1) // 3 * 3 + 1, 1)
            for m in relative.finditer(q):
                if m["named"]:
                    start = anchor - timedelta(days=m["named"] == "yesterday")
                    add(m, start, start + timedelta(days=1), "day")
                elif m["n"]:
                    n = int(m["n"]) if m["n"].isdigit() else _WORDS_TO_NUM[m["n"]]
                    if n < 1:
                        continue
                    if m["units"].startswith("month"):
                        start = date(*_shift_month(anchor.year, anchor.month, 1 - n), 1)
                        add(m, start, date(*_shift_month(anchor.year, anchor.month, 1), 1), "range")
                    else:
                        days = n * (7 if m["units"].startswith("week") else 1)
                        add(m, anchor - timedelta(days=days - 1), anchor + timedelta(days=1), "range")
                else:
                    before = m["which"] in ("last", "previous", "past")
                    unit = m["unit"] or ("year" if "y" in m["todate"].split()[0] else "month")
                    if unit == "week":
                        start = monday - timedelta(days=7 * before)
                        add(m, start, start + timedelta(days=7), "week")
                    elif unit == "month":
                        add(m, *month(*_shift_month(this_month.year, this_month.month, -int(before))), "month")
                    elif unit == "quarter":
                        start = date(*_shift_month(quarter.year, quarter.month, -3 * int(before)), 1)
                        add(m, start, date(*_shift_month(start.year, start.month, 3), 1), "quarter")
                    else:
                        year = anchor.year - int(before)
                        add(m, date(year, 1, 1), date(year + 1, 1, 1), "year")
            for m in quarter_alone.finditer(q):
                start = date(anchor.year, (int(m[1]) - 1) * 3 + 1, 1)
                if start > anchor:
                    start = date(anchor.year - 1, start.month, 1)
                add(m, start, date(*_shift_month(start.year, start.month, 3), 1), "quarter")
            for m in months_alone.finditer(q):
                name = "a" if m["a"] else "b"
                number = _MONTHS[m[name]]
                past = m[0].startswith("last ")
                year = anchor.year if (number < anchor.month or (number == anchor.month and not past)) else anchor.year - 1
                start, end = month(year, number)
                if not any(m.start(name) < p.span[1] and p.span[0] < m.end(name) for p in found):
                    found.append(Period(start, end, "month", (m.start() if past or m[0].startswith("this ") else m.start(name), m.end(name))))
        for m in re.finditer(rf"\b{_YEAR}\b", q):
            add(m, date(int(m[0]), 1, 1), date(int(m[0]) + 1, 1, 1), "year")
        found.sort(key=lambda p: p.span)
        return found, problem

    def _combine_periods(
        self, q: str, periods: List[Period], date_col: Optional[str], compare: bool, used: _Used
    ) -> Tuple[Optional[str], str, Optional[str]]:
        """(SQL condition, the period in words, a time split when two periods are compared)."""
        if not periods:
            return None, "all dates", None
        first = periods[0]
        if len(periods) == 1:
            between = re.search(r"\bbetween\s+$", q[: first.span[0]])
            if between and first.unit == "range":
                used.take(between.span())
            lead = re.search(r"\b(since|from|after|before|until|till|up to)\s+$", q[: first.span[0]])
            onwards = re.match(r"\s+(?:onwards?|till date|to date|till now|until now|up to now)\b", q[first.span[1]:])
            # "Sales from March" is March's sales; "from March onwards" is everything since.
            if lead and (lead[1] != "from" or onwards):
                used.take(lead.span())
                word = lead[1]
                if word in ("since", "from"):
                    if onwards:
                        used.take((first.span[1], first.span[1] + onwards.end()))
                    return f"{date_col} >= {_sql_str(first.start.isoformat())}", f"from {_day_label(first.start)}", None
                if word == "after":
                    return f"{date_col} >= {_sql_str(first.end.isoformat())}", f"from {_day_label(first.end)}", None
                end = first.start if word == "before" else first.end
                return f"{date_col} < {_sql_str(end.isoformat())}", f"up to {_day_label(end - timedelta(days=1))}", None
            return first.sql(str(date_col)), first.label, None
        if len(periods) > 2:
            return None, "", None
        second = periods[1]
        gap = q[first.span[1]: second.span[0]]
        between = re.search(r"\bbetween\s+$", q[: first.span[0]])
        if re.fullmatch(r"\s*(?:to|until|till|through|-)\s*", gap) or (between and gap.strip() == "and"):
            used.take((first.span[1], second.span[0]))
            if between:
                used.take(between.span())
            if first.start < second.end:
                whole = Period(first.start, second.end, "range", first.span)
                return whole.sql(str(date_col)), whole.label, None
            return None, "", None
        together = compare or re.fullmatch(r"\s*(?:,|and|&|or)\s*(?:in\s+)?", gap)
        if together and first.unit == second.unit and first.start != second.start:
            sql = f"(({first.sql(str(date_col))}) OR ({second.sql(str(date_col))}))"
            grain = first.unit if first.unit in ("month", "year") else "period"
            return sql, f"{first.label} and {second.label}", grain
        return None, "", None


def _as_date(text: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(text)[:10])
    except ValueError:
        return None


def _and(items: List[str], word: str = "and") -> str:
    if len(items) < 2:
        return "".join(items)
    return ", ".join(items[:-1]) + f" {word} " + items[-1]
