"""Nigerian public holidays, so alerts don't call a holiday's quiet (or busy) day unusual.

Fixed-date holidays and Easter are worked out for any year. The Muslim holidays follow the moon, so
their dates here are the expected ones; the Federal Government declares the exact days, often adding
a day. A workspace owner can add any day (a declared extra holiday, a store closure, a strike) on the
Alerts page; those are kept in ``holidays.json`` beside the workspace's data.

A day within one day of a holiday is treated as a holiday too: shops close early the day before and
restock the day after, and the moon can move a date by a day.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, Iterable, List

FIXED = ((1, 1, "New Year's Day"), (5, 1, "Workers' Day"), (6, 12, "Democracy Day"), (10, 1, "Independence Day"),
         (12, 25, "Christmas Day"), (12, 26, "Boxing Day"))

# Expected dates; the Federal Government confirms them each year.
MOON: Dict[int, tuple] = {
    2024: (("2024-04-10", "Eid-el-Fitr"), ("2024-04-11", "Eid-el-Fitr holiday"), ("2024-06-16", "Eid-el-Kabir"),
           ("2024-06-17", "Eid-el-Kabir holiday"), ("2024-09-16", "Eid-el-Maulud")),
    2025: (("2025-03-30", "Eid-el-Fitr"), ("2025-03-31", "Eid-el-Fitr holiday"), ("2025-06-06", "Eid-el-Kabir"),
           ("2025-06-09", "Eid-el-Kabir holiday"), ("2025-09-05", "Eid-el-Maulud")),
    2026: (("2026-03-20", "Eid-el-Fitr"), ("2026-05-27", "Eid-el-Kabir"), ("2026-08-26", "Eid-el-Maulud")),
    2027: (("2027-03-09", "Eid-el-Fitr"), ("2027-05-16", "Eid-el-Kabir"), ("2027-08-15", "Eid-el-Maulud")),
}

MAX_EXTRA = 100
FILE_NAME = "holidays.json"


def easter(year: int) -> date:
    """Easter Sunday (Western), by the anonymous Gregorian algorithm."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    lv = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * lv) // 451
    month = (h + lv - 7 * m + 114) // 31
    day = (h + lv - 7 * m + 114) % 31 + 1
    return date(year, month, day)


def national(years: Iterable[int]) -> Dict[date, str]:
    out: Dict[date, str] = {}
    for y in years:
        for m, d, name in FIXED:
            out[date(y, m, d)] = name
        e = easter(y)
        out[e - timedelta(days=2)] = "Good Friday"
        out[e + timedelta(days=1)] = "Easter Monday"
        for iso, name in MOON.get(y, ()):
            out[date.fromisoformat(iso)] = name
    return out


def load_extra(data_dir: Path) -> List[Dict[str, str]]:
    try:
        raw = json.loads((Path(data_dir) / FILE_NAME).read_text())
    except (FileNotFoundError, ValueError):
        return []
    out = []
    for item in raw if isinstance(raw, list) else []:
        try:
            day = date.fromisoformat(str(item.get("date")))
        except (ValueError, AttributeError):
            continue
        out.append({"date": day.isoformat(), "name": str(item.get("name") or "Closed")[:60]})
    return out


def save_extra(data_dir: Path, items: List[Dict[str, str]]) -> List[Dict[str, str]]:
    clean: Dict[str, str] = {}
    for item in items[:MAX_EXTRA]:
        day = date.fromisoformat(str(item["date"]))  # raises ValueError on a bad date
        clean[day.isoformat()] = " ".join(str(item.get("name") or "Closed").split())[:60] or "Closed"
    out = [{"date": d, "name": n} for d, n in sorted(clean.items())]
    path = Path(data_dir) / FILE_NAME
    path.write_text(json.dumps(out))
    return out


def calendar(data_dir: Path, years: Iterable[int]) -> Dict[date, str]:
    """National holidays for those years plus the workspace's own days."""
    out = national(years)
    for item in load_extra(data_dir):
        out[date.fromisoformat(item["date"])] = item["name"]
    return out


def near(day: date, table: Dict[date, str]) -> str:
    """The holiday on, or one day either side of, ``day``; "" when there is none."""
    for delta in (0, -1, 1):
        name = table.get(day + timedelta(days=delta))
        if name:
            return name
    return ""
