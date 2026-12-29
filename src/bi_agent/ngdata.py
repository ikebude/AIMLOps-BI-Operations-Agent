"""Reading the spreadsheets Nigerian businesses and banks actually export.

The same small reader is copied into each product, so a file reads the same everywhere. It uses
only the standard library, so it behaves the same whatever pandas version a product pins.

- Phone numbers: 08031234567, +2348031234567, 2348031234567, 0803 123 4567 and 8031234567 (Excel
  dropped the 0) are one number, written +2348031234567.
- Amounts: 2,500, N2,500, ₦2,500.50, NGN 1,500, (4,000), -3,000, 2,500.00 CR, 15k, 1.5m.
- Dates: 2026-12-03, 2026-12-03 14:22:10, 03/12/2026, 3-Dec-2026, 03-DEC-26, Dec 3 2026,
  3rd Dec 2026, 03 Dec 2026, 14:22, Excel day numbers. Day-first unless the column itself shows
  month-first (a value like 12/29/2026). The order is decided for the whole column, never per value,
  so 03/04/2026 can't mean 3 April on one row and 4 March on the next.
- The header row: statements often have account details above the table. ``find_header_row``
  finds the row where the table starts.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Iterable, List, Optional, Sequence, Tuple

# ---- phone numbers -----------------------------------------------------------------------------

_MOBILE = re.compile(r"^(?:\+?234|0)?([789][01]\d{8})$")


def nigerian_mobile(raw: object) -> str:
    """A Nigerian mobile number as +234XXXXXXXXXX, or "" when the text isn't one."""
    s = re.sub(r"[\s\-().]", "", str(raw or ""))
    if s.startswith("00234"):
        s = s[2:]
    m = _MOBILE.match(s)
    return f"+234{m.group(1)}" if m else ""


def id_key(raw: object) -> str:
    """A customer id as it should be compared: phones in one form, anything else trimmed."""
    text = " ".join(str(raw or "").split())
    return nigerian_mobile(text) or text


# ---- amounts -----------------------------------------------------------------------------------

_SUFFIX = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}
_AMOUNT = re.compile(r"^(\d+(?:\.\d+)?)([kmb])?$", re.I)


def parse_amount(raw: object) -> Tuple[Optional[float], Optional[str]]:
    """(amount, side) from money text. side is "cr", "dr" or None when the text doesn't say.

    The amount keeps its sign: brackets and a leading minus make it negative. DR/CR only set the
    side. Anything else with letters in it (other than the currency and a k/m/b multiplier) is not
    read, so "15 bags" never becomes 15.
    """
    if raw is None:
        return None, None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw), None
    s = str(raw).strip()
    if not s:
        return None, None
    side = None
    m = re.search(r"\s*\b(cr|dr)\.?$", s, re.I)
    if m:
        side = m.group(1).lower()
        s = s[: m.start()].strip()
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative, s = True, s[1:-1].strip()
    if s.startswith("-"):
        negative, s = True, s[1:].strip()
    elif s.startswith("+"):
        s = s[1:].strip()
    s = re.sub(r"^(?:ngn|₦|n)\s*", "", s, flags=re.I)
    s = re.sub(r"\s*(?:ngn|naira)$", "", s, flags=re.I)
    if s.startswith("-"):  # ₦-2,000
        negative, s = True, s[1:].strip()
    s = s.replace(",", "").replace(" ", "").replace("\u00a0", "")
    m = _AMOUNT.match(s)
    if not m:
        return None, side
    value = float(m.group(1)) * _SUFFIX.get((m.group(2) or "").lower(), 1)
    return (-value if negative else value), side


def amount(raw: object) -> Optional[float]:
    """Just the number, signed (CR/DR ignored)."""
    return parse_amount(raw)[0]


# ---- dates -------------------------------------------------------------------------------------

_MONTHS = {
    m: i + 1
    for i, names in enumerate(
        [("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",),
         ("jun", "june"), ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"),
         ("oct", "october"), ("nov", "november"), ("dec", "december")]
    )
    for m in names
}
_TIME_TAIL = re.compile(r"[,\s]*(?:t|\s)?\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?\s*(?:[ap]\.?m\.?)?(?:\s*(?:z|[+-]\d{2}:?\d{2}|wat|utc))?$",
                        re.I)
_ISO = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$")
_NUMERIC = re.compile(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{2}|\d{4})$")
_DAY_MON_YEAR = re.compile(r"^(\d{1,2})(?:st|nd|rd|th)?[\s\-/.,]+([a-z]+)\.?[\s\-/.,]+(\d{2}|\d{4})$", re.I)
_MON_DAY_YEAR = re.compile(r"^([a-z]+)\.?[\s\-/.]+(\d{1,2})(?:st|nd|rd|th)?,?[\s\-/.]+(\d{2}|\d{4})$", re.I)

EARLIEST = date(1990, 1, 1)


def _year(y: str) -> int:
    n = int(y)
    return n + 2000 if len(y) == 2 else n


def _make(y: int, m: int, d: int) -> Optional[date]:
    try:
        out = date(y, m, d)
    except ValueError:
        return None
    return out if out >= EARLIEST else None


def _clean(raw: object) -> str:
    s = str(raw or "").strip().strip('"').strip()
    iso_t = re.match(r"^(\d{4}-\d{2}-\d{2})[tT]", s)
    if iso_t:
        return iso_t.group(1)
    return _TIME_TAIL.sub("", s).strip().rstrip(",").strip()


def _numeric_parts(raw: object) -> Optional[Tuple[int, int, int]]:
    m = _NUMERIC.match(_clean(raw))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), _year(m.group(3))


def date_order(values: Iterable[object]) -> Tuple[str, bool]:
    """("dmy" or "mdy", sure) for a column. Day-first unless a value can only be month-first.

    sure is False when every numeric date in the column could be read either way (all parts <= 12);
    the screen that confirms an upload should then say which reading was used.
    """
    dmy_only = mdy_only = False
    saw_numeric = False
    for v in values:
        parts = _numeric_parts(v)
        if not parts:
            continue
        saw_numeric = True
        a, b, _ = parts
        if a > 12 >= b:
            dmy_only = True
        elif b > 12 >= a:
            mdy_only = True
    if mdy_only and not dmy_only:
        return "mdy", True
    return "dmy", (dmy_only or not saw_numeric)


def parse_date(raw: object, order: str = "dmy") -> Optional[date]:
    """One date. ``order`` says how to read 03/04/2026; work it out per column with ``date_order``."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return _excel(float(raw))
    s = _clean(raw)
    if not s:
        return None
    m = _ISO.match(s)
    if m:
        return _make(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = _NUMERIC.match(s)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), _year(m.group(3))
        return _make(y, b, a) if order == "dmy" else _make(y, a, b)
    m = _DAY_MON_YEAR.match(s)
    if m and m.group(2).lower() in _MONTHS:
        return _make(_year(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
    m = _MON_DAY_YEAR.match(s)
    if m and m.group(1).lower() in _MONTHS:
        return _make(_year(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)))
    if re.fullmatch(r"\d{5}(?:\.\d+)?", s):
        return _excel(float(s))
    return None


def _excel(n: float) -> Optional[date]:
    """An Excel day number (days since 30 Dec 1899) in a sensible range."""
    if 30000 < n < 80000:
        return (datetime(1899, 12, 30) + timedelta(days=int(n))).date()
    return None


def parse_dates(values: Sequence[object]) -> Tuple[List[Optional[date]], str, bool]:
    """Every value of one column, read with one order. Returns (dates, order, sure)."""
    order, sure = date_order(values)
    return [parse_date(v, order) for v in values], order, sure


# ---- where the table starts --------------------------------------------------------------------

def _is_number_like(cell: str) -> bool:
    return amount(cell) is not None or parse_date(cell) is not None


def find_header_row(rows: Sequence[Sequence[object]], scan: int = 40) -> int:
    """Index of the row that holds the column names.

    Bank and POS exports put account details above the table ("Account Name: ...", "Period: ...").
    Those lines are narrower than the table. The header is the first row that is about as wide as
    the widest row near the top, is mostly words (not numbers or dates), and has a row of data under
    it. A file that starts with its header gives 0.
    """
    rows = [[("" if c is None else str(c)).strip() for c in r] for r in rows[: scan + 10]]
    if not rows:
        return 0

    def filled(r: List[str]) -> int:
        return sum(1 for c in r if c)

    widest = max(filled(r) for r in rows)
    if widest < 2:
        return 0
    need = max(2, -(-widest * 6 // 10))  # at least 60% of the widest row, rounded up
    for i, r in enumerate(rows[:scan]):
        n = filled(r)
        if n < need:
            continue
        words = sum(1 for c in r if c and not _is_number_like(c))
        if words * 4 < n * 3:
            continue
        nxt = next((x for x in rows[i + 1:] if filled(x)), None)
        if nxt is None or filled(nxt) * 2 >= n:
            return i
    return 0
