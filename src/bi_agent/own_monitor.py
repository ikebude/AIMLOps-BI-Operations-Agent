"""Alerts and a weekly summary for a business's OWN data, driven by its confirmed definitions.

The retail monitor (monitor.py) knows the demo schema. This one works on whatever the owner
uploaded: every table with a date column and confirmed amounts.

Alerts: for each amount, the daily total for the whole business and for each value of its small
categories (up to MAX_SPLIT_VALUES, such as branches). A recent day is compared only with the same
weekday in the weeks before (Saturdays with Saturdays), because most shops have a weekly rhythm and
a normal busy Saturday is not news. It is flagged when it is far from that usual level (a robust
z-score against the median and MAD) and also changed by a minimum percent. Days on or next to a
public holiday (holidays.py, plus days the owner adds) are neither flagged nor used as the usual.
A run of unusual days is one alert ("third day in a row"), and when the whole business and a branch
move together the branch is named inside the business's alert instead of raising its own.

Weekly summary: the last 7 days against the 7 before, per amount, the biggest movers in each
category, and the week's alerts, written as plain sentences.

Only the standard library and SQLite are used, and all SQL is built from confirmed column names
(checked identifiers), never from text a person typed.

Run ``python -m src.bi_agent.own_monitor send-digests`` weekly to email each workspace's owners.
"""

from __future__ import annotations

import re
import sqlite3
import statistics
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.bi_agent import holidays

WINDOW_DAYS = 63          # trading days looked at (about nine weeks)
ALERT_DAYS = 7            # the most recent ones are checked
MIN_BASELINE_DAYS = 14
SAME_WEEKDAYS = 6         # the usual level is the median of up to six earlier same weekdays
MIN_SAME_WEEKDAYS = 3
Z_THRESHOLD = 3.0
MIN_CHANGE = 0.30         # and at least 30% away from usual
MAX_SPLIT_VALUES = 12
MAX_ALERTS = 20

_IDENT_OK = set("abcdefghijklmnopqrstuvwxyz0123456789_")


def _ident(name: str) -> str:
    """Column and table names come from confirmed definitions; check them anyway."""
    if not name or not set(name) <= _IDENT_OK or name[0].isdigit():
        raise ValueError(f"unexpected identifier {name!r}")
    return name


def _is_money(column: str) -> bool:
    return any(w in column for w in ("ngn", "naira", "amount", "revenue", "sales", "value", "total", "price"))


def fmt_value(value: float, column: str) -> str:
    prefix = "₦" if ("ngn" in column or "naira" in column) else ""
    if abs(value) >= 100 or float(value).is_integer():
        return f"{prefix}{value:,.0f}"
    return f"{prefix}{value:,.2f}"


def _label(entry: Dict[str, Any], key: str) -> str:
    """The name a person would use: "amount ngn" is an amount, and the ₦ already says naira."""
    label = str(entry.get("label") or key.replace("_", " "))
    plain = re.sub(r"\s*\(?(naira|ngn|usd)\)?$", "", label, flags=re.I) or label
    return "quantity" if plain.lower() == "qty" else plain


def _day(iso: str) -> str:
    """2026-12-28 as "28 Dec"."""
    d = date.fromisoformat(iso[:10])
    return f"{d.day} {d:%b}"


def _tables(defs: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
    if defs.get("status") != "confirmed":
        return []
    return [(name, t) for name, t in (defs.get("tables") or {}).items() if t.get("date_column") and t.get("measures")]


def _summable(entry: Dict[str, Any]) -> bool:
    return str(entry.get("agg", "sum")).lower() == "sum"


def _series(
    conn: sqlite3.Connection, table: str, date_col: str, value_col: str, since: str, split_col: Optional[str] = None
) -> Dict[Tuple[str, Optional[str]], float]:
    t, d, v = _ident(table), _ident(date_col), _ident(value_col)
    if split_col:
        s = _ident(split_col)
        sql = f"SELECT substr({d}, 1, 10), {s}, SUM({v}) FROM {t} WHERE {d} >= ? GROUP BY 1, 2"
        return {(r[0], str(r[1])): float(r[2] or 0) for r in conn.execute(sql, (since,))}
    sql = f"SELECT substr({d}, 1, 10), SUM({v}) FROM {t} WHERE {d} >= ? GROUP BY 1"
    return {(r[0], None): float(r[1] or 0) for r in conn.execute(sql, (since,))}


def _trading_days(conn: sqlite3.Connection, table: str, date_col: str) -> List[str]:
    t, d = _ident(table), _ident(date_col)
    rows = conn.execute(
        f"SELECT DISTINCT substr({d}, 1, 10) FROM {t} WHERE {d} IS NOT NULL ORDER BY 1 DESC LIMIT ?", (WINDOW_DAYS,)
    ).fetchall()
    return sorted(r[0] for r in rows if r[0])


def _check(values: List[float]) -> Tuple[float, float]:
    med = statistics.median(values)
    mad = statistics.median(abs(v - med) for v in values)
    # A floor on the spread stops a perfectly flat history from flagging tiny wobbles; with only a
    # few same-weekday points it is 10% of the usual level.
    # Small counts (units, customers) jump around by about their square root on their own.
    sigma = max(1.4826 * mad, abs(med) * 0.10, abs(med) ** 0.5, 1e-9)
    return med, sigma


WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def detect(defs: Dict[str, Any], db_file: Path) -> List[Dict[str, Any]]:
    raw: List[Dict[str, Any]] = []
    data_dir = Path(db_file).parent
    with sqlite3.connect(f"file:{Path(db_file).as_posix()}?mode=ro", uri=True) as conn:
        for table, t in _tables(defs):
            date_col = t["date_column"]
            days = _trading_days(conn, table, date_col)
            if len(days) < MIN_BASELINE_DAYS + ALERT_DAYS:
                continue  # too little history to know what usual looks like
            parsed = {d: date.fromisoformat(d) for d in days}
            cal = holidays.calendar(data_dir, {parsed[d].year for d in days})
            alert_days = days[-ALERT_DAYS:]
            baseline_days = [d for d in days[:-ALERT_DAYS] if not holidays.near(parsed[d], cal)]
            splits: List[Tuple[Optional[str], str, Optional[str]]] = [(None, "", None)]
            for d_key, d in (t.get("dimensions") or {}).items():
                n_values = len(d.get("values") or [])
                if 1 < n_values <= MAX_SPLIT_VALUES:
                    splits.append((d["column"], _label(d, d_key), d_key))
            for m_key, m in (t.get("measures") or {}).items():
                if not _summable(m):
                    continue
                m_label = _label(m, m_key)
                for split_col, split_label, _ in splits:
                    data = _series(conn, table, date_col, m["column"], days[0], split_col)
                    groups = sorted({g for (_, g) in data}, key=lambda g: (g is not None, str(g)))
                    for group in groups:
                        for day in alert_days:
                            when = parsed[day]
                            if holidays.near(when, cal):
                                continue
                            same = [x for x in baseline_days if parsed[x].weekday() == when.weekday()][-SAME_WEEKDAYS:]
                            base = [data.get((x, group), 0.0) for x in same]
                            if len(base) < MIN_SAME_WEEKDAYS or sum(1 for v in base if v) < MIN_SAME_WEEKDAYS - 1:
                                continue  # too few earlier same weekdays for this line
                            med, sigma = _check(base)
                            obs = data.get((day, group), 0.0)
                            z = (obs - med) / sigma
                            change = (obs - med) / med if med else 0.0
                            if abs(z) < Z_THRESHOLD or abs(change) < MIN_CHANGE:
                                continue
                            raw.append({
                                "date": day, "table": table, "measure": m_label, "column": m["column"],
                                "split": split_label or None, "value": group, "observed": round(obs, 2),
                                "usual": round(med, 2), "change_pct": round(100 * change, 1), "robust_z": round(z, 2),
                                "direction": "spike" if obs > med else "drop", "weekday": WEEKDAYS[when.weekday()],
                                "_order": days.index(day),
                            })
    return _finish(raw)


SAME_MOVE_POINTS = 15     # sales up 48% and cost up 45% on one day is one piece of news


def _lead_rank(a: Dict[str, Any]) -> int:
    """Which amount speaks for the day: money coming in, then counts, then costs."""
    if re.search(r"cost|expense|spend|discount|return|refund", a["measure"], re.I):
        return 2
    return 0 if _is_money(a["column"]) else 1


def _fold_measures(alerts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Sales, cost and units of one branch on one day usually move together. Say it once."""
    lead: Dict[tuple, Dict[str, Any]] = {}
    out = []
    for a in sorted(alerts, key=_lead_rank):
        first = lead.setdefault((a["table"], a["split"], a["value"], a["date"], a["direction"]), a)
        if first is not a and abs(first["change_pct"] - a["change_pct"]) <= SAME_MOVE_POINTS:
            first.setdefault("with", []).append(a["measure"])
            continue
        out.append(a)
    return out


def _finish(raw: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One alert per run of unusual days, branches folded into the business's own alert, plain notes."""
    runs: Dict[tuple, List[Dict[str, Any]]] = {}
    for a in sorted(raw, key=lambda a: a["_order"]):
        key = (a["table"], a["measure"], a["split"], a["value"], a["direction"])
        run = runs.setdefault(key, [])
        if run and a["_order"] == run[-1]["_order"] + 1:
            run.append(a)
        else:
            run.clear()
            run.append(a)  # only the latest run of each line is kept
    alerts = []
    for run in runs.values():
        last = dict(run[-1])
        last["days_in_a_row"] = len(run)
        last["since"] = run[0]["date"]
        alerts.append(last)
    totals = {(a["table"], a["measure"], a["date"], a["direction"]): a for a in alerts if a["value"] is None}
    out = []
    for a in alerts:
        total = totals.get((a["table"], a["measure"], a["date"], a["direction"]))
        if a["value"] is not None and total is not None:
            total.setdefault("parts", []).append({"split": a["split"], "value": a["value"], "change_pct": a["change_pct"]})
            continue
        out.append(a)
    out = _fold_measures(out)
    for a in out:
        subject = f"{a['measure'].capitalize()} for {a['value']}" if a["value"] is not None else f"Total {a['measure']}"
        word = "above" if a["direction"] == "spike" else "below"
        note = (f"{subject} on {_day(a['date'])} came to {fmt_value(a['observed'], a['column'])}, "
                f"{abs(round(a['change_pct']))}% {word} the usual for a {a['weekday']} ({fmt_value(a['usual'], a['column'])}).")
        if a["days_in_a_row"] > 1:
            note += f" That makes {a['days_in_a_row']} days in a row, since {_day(a['since'])}."
        parts = sorted(a.get("parts") or [], key=lambda p: abs(p["change_pct"]), reverse=True)
        if parts:
            names = ", ".join(str(p["value"]) for p in parts[:3])
            note += f" Mostly from {names}."
        if a.get("with"):
            names = [n if i else n.capitalize() for i, n in enumerate(a["with"])]
            note += f" {', '.join(names[:-1]) + ' and ' if names[1:] else ''}{names[-1]} moved with it."
        a["note"] = note
        a["severity"] = "critical" if abs(a["robust_z"]) >= 6 else "warning"
        a.pop("_order", None)
        a.pop("column", None)
    out.sort(key=lambda a: (a["date"], abs(a["robust_z"])), reverse=True)
    return out[:MAX_ALERTS]


def _sum_between(conn: sqlite3.Connection, table: str, date_col: str, col: str, start: str, end: str,
                 split_col: Optional[str] = None) -> Dict[Optional[str], float]:
    t, d, c = _ident(table), _ident(date_col), _ident(col)
    if split_col:
        s = _ident(split_col)
        rows = conn.execute(
            f"SELECT {s}, SUM({c}) FROM {t} WHERE {d} >= ? AND {d} < ? GROUP BY {s}", (start, end)
        ).fetchall()
        return {str(r[0]): float(r[1] or 0) for r in rows}
    row = conn.execute(f"SELECT SUM({c}) FROM {t} WHERE {d} >= ? AND {d} < ?", (start, end)).fetchone()
    return {None: float(row[0] or 0)}


def _pct(now: float, before: float) -> Optional[float]:
    return round(100 * (now - before) / before, 1) if before else None


def weekly_digest(defs: Dict[str, Any], db_file: Path, workspace_name: str = "") -> Dict[str, Any]:
    tables = _tables(defs)
    if not tables:
        return {"available": False, "text": "Confirm what your columns mean on the Column meanings page to get a weekly summary."}
    out_tables: List[Dict[str, Any]] = []
    lines: List[str] = []
    with sqlite3.connect(f"file:{Path(db_file).as_posix()}?mode=ro", uri=True) as conn:
        for table, t in tables:
            date_col = t["date_column"]
            latest = conn.execute(f"SELECT MAX(substr({_ident(date_col)}, 1, 10)) FROM {_ident(table)}").fetchone()[0]
            if not latest:
                continue
            end_day = date.fromisoformat(latest) + timedelta(days=1)
            this_start, prev_start = end_day - timedelta(days=7), end_day - timedelta(days=14)
            period = {"from": this_start.isoformat(), "to": latest}
            measures_out = []
            for m_key, m in (t.get("measures") or {}).items():
                if not _summable(m):
                    continue
                now = _sum_between(conn, table, date_col, m["column"], this_start.isoformat(), end_day.isoformat())[None]
                before = _sum_between(conn, table, date_col, m["column"], prev_start.isoformat(), this_start.isoformat())[None]
                change = _pct(now, before)
                movers = []
                for d_key, d in (t.get("dimensions") or {}).items():
                    if len(d.get("values") or []) < 2:
                        continue
                    a = _sum_between(conn, table, date_col, m["column"], this_start.isoformat(), end_day.isoformat(), d["column"])
                    b = _sum_between(conn, table, date_col, m["column"], prev_start.isoformat(), this_start.isoformat(), d["column"])
                    for value in set(a) | set(b):
                        diff = a.get(value, 0.0) - b.get(value, 0.0)
                        if diff:
                            movers.append({"split": _label(d, d_key), "value": value, "this_week": round(a.get(value, 0.0), 2),
                                           "last_week": round(b.get(value, 0.0), 2), "change": round(diff, 2),
                                           "change_pct": _pct(a.get(value, 0.0), b.get(value, 0.0))})
                movers.sort(key=lambda x: abs(x["change"]), reverse=True)
                label = _label(m, m_key)
                measures_out.append({"measure": label, "column": m["column"], "this_week": round(now, 2), "last_week": round(before, 2),
                                     "change_pct": change, "top_movers": movers[:6]})
                if change is None:
                    lines.append(f"{label.capitalize()}: {fmt_value(now, m['column'])} this week.")
                else:
                    word = "up" if change >= 0 else "down"
                    lines.append(
                        f"{label.capitalize()}: {fmt_value(now, m['column'])} this week, {word} {abs(change):.0f}% "
                        f"from {fmt_value(before, m['column'])} the week before."
                    )
                for mv in movers[:2]:
                    word = "up" if mv["change"] > 0 else "down"
                    lines.append(
                        f"  {mv['value']} ({mv['split']}): {word} {fmt_value(abs(mv['change']), m['column'])}."
                    )
            out_tables.append({"table": table, "period": period, "measures": measures_out})
    alerts = [a for a in detect(defs, db_file)]
    if alerts:
        lines.append("Unusual days:")
        lines += [f"  {a['note']}" for a in alerts[:5]]
    else:
        lines.append("No unusual days this week.")
    title = f"Weekly summary for {workspace_name}" if workspace_name else "Weekly summary"
    return {"available": True, "title": title, "tables": out_tables, "alerts": alerts[:10], "text": "\n".join(lines)}


def send_digests() -> int:
    """Email each confirmed workspace's owners their weekly summary. Returns emails queued."""
    from src.bi_agent import datasets, mail
    from src.bi_agent.workspaces import get_control_plane, workspace_data_dir

    control = get_control_plane()
    queued = 0
    for ws in control.admin_list_workspaces():
        if ws["suspended"]:
            continue
        data_dir = workspace_data_dir(ws["id"])
        defs = datasets.load_definitions(data_dir)
        if defs.get("status") != "confirmed":
            continue
        digest = weekly_digest(defs, data_dir / "retail_ops.db", ws["name"])
        if not digest.get("available"):
            continue
        for member in control.members(ws["id"]):
            if member["role"] != "owner" or not control.wants_digest(int(member["id"])):
                continue
            body = (
                f"{digest['text']}\n\nAsk a follow-up question at {mail.public_url()}/app/\n\n"
                f"To stop these emails, turn off the weekly summary on \"Your account\".\n{mail.APP_NAME}"
            )
            mail.enqueue(control, member["email"], digest["title"], body, send_now=False)
            queued += 1
    mail.send_pending(control)
    return queued


if __name__ == "__main__":
    if sys.argv[1:2] == ["send-digests"]:
        print(f"Queued {send_digests()} weekly summary email(s).")
        sys.exit(0)
    print("usage: python -m src.bi_agent.own_monitor send-digests")
    sys.exit(2)
