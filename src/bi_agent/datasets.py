"""A workspace's own data: Excel or CSV uploads, column profiling and confirmed definitions.

Flow:
1. The owner uploads a file. It becomes one table in the workspace's own SQLite file.
   Column names are cleaned, numbers lose currency signs and thousands commas, and dates
   are stored as YYYY-MM-DD text.
2. A draft of definitions is written: which columns are amounts (measures, with how to
   add them up), which are categories (dimensions, with their values), and which is the date.
3. The owner edits the draft if needed and confirms it. Only confirmed definitions are used
   to answer plain-English questions (generic_compiler.py).

Definitions live in ``definitions.json`` beside the workspace's database.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from src.bi_agent import ngdata

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_XLSX_UNPACKED_BYTES = 200 * 1024 * 1024
MAX_COLUMNS = 200
MAX_ROWS = 1_000_000
MAX_DIMENSION_VALUES = 100
MAX_TABLES = 50
DEMO_TABLES = ("stores", "products", "daily_sales", "staff")

CSV_TYPES = {"text/csv", "application/csv", "text/plain"}
XLSX_TYPES = {
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/octet-stream",
}

_RESERVED = {
    "select", "from", "where", "group", "order", "by", "limit", "table", "index", "key", "values",
    "user", "case", "when", "then", "else", "end", "and", "or", "not", "in", "is", "null", "as", "on",
    "join", "having", "union", "all", "distinct", "default", "check", "primary", "references", "to",
    "into", "set", "with", "offset", "between", "like", "exists", "transaction", "column", "row",
    "date", "time", "timestamp", "datetime", "current_date", "current_time",
}
_IDENT_RE = re.compile(r"^[a-z][a-z0-9_]{0,59}$")
_AVG_HINTS = ("price", "rate", "pct", "percent", "ratio", "age", "score", "avg", "average", "margin_pct")
_ID_HINTS = re.compile(r"(^id$|_id$|^id_|_no$|_number$|^phone|^email|_code$)")
# A column that names the order a line belongs to. "How many sales" then counts orders, not lines,
# because one receipt with three items is one sale.
_ORDER_HINTS = re.compile(r"(order|invoice|receipt|transaction|txn|ticket|bill|ref)")


class DatasetError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


# ---- names ---------------------------------------------------------------------------------
def clean_identifier(raw: str, fallback: str = "column") -> str:
    name = re.sub(r"[^a-z0-9]+", "_", str(raw).strip().lower()).strip("_")
    if not name:
        name = fallback
    if name[0].isdigit():
        name = f"c_{name}"
    if name.startswith("sqlite"):
        name = f"t_{name}"
    name = name[:55].rstrip("_")
    if name in _RESERVED:
        name = f"{name}_"
    return name


def is_identifier(name: Any) -> bool:
    return isinstance(name, str) and bool(_IDENT_RE.match(name)) and name not in _RESERVED


def _unique_columns(columns: List[Any]) -> List[str]:
    seen: Dict[str, int] = {}
    out: List[str] = []
    for i, col in enumerate(columns):
        base = clean_identifier(col, fallback=f"column_{i + 1}")
        name = base
        while name in seen:
            seen[base] += 1
            name = f"{base}_{seen[base]}"
        seen.setdefault(base, 1)
        seen.setdefault(name, 1)
        out.append(name)
    return out


# ---- parsing -------------------------------------------------------------------------------
def _check_xlsx_size(content: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            unpacked = sum(info.file_size for info in zf.infolist())
    except zipfile.BadZipFile:
        raise DatasetError("That file is not a valid .xlsx workbook.", 422)
    if unpacked > MAX_XLSX_UNPACKED_BYTES:
        raise DatasetError("That workbook is too large once unpacked (limit 200 MB).", 413)


def _read_rows(content: bytes, is_xlsx: bool) -> List[List[str]]:
    """Every row of the CSV, or of the workbook's first sheet, as text."""
    if is_xlsx:
        raw = pd.read_excel(io.BytesIO(content), sheet_name=0, dtype=str, engine="openpyxl", header=None)
        return [["" if pd.isna(v) else str(v) for v in row] for row in raw.itertuples(index=False)]
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("latin-1")
    return [row for row in csv.reader(io.StringIO(text))]


def parse_upload(content: bytes, content_type: str) -> pd.DataFrame:
    """Read CSV or the first sheet of an .xlsx file into text columns.

    Bank, POS and store exports often have account details above the table; reading starts at the
    row that holds the column names (``df.attrs["header_row"]`` is its 0-based line).
    """
    if not content:
        raise DatasetError("The file is empty.", 422)
    if len(content) > MAX_UPLOAD_BYTES:
        raise DatasetError("Files can be up to 20 MB.", 413)
    kind = (content_type or "").split(";")[0].strip().lower()
    is_xlsx = kind in XLSX_TYPES and content[:2] == b"PK"
    if not is_xlsx and kind not in CSV_TYPES:
        raise DatasetError("Upload a .csv (text/csv) or .xlsx file.", 415)
    try:
        if is_xlsx:
            _check_xlsx_size(content)
        rows = _read_rows(content, is_xlsx)
    except DatasetError:
        raise
    except Exception as exc:  # pandas and csv raise many parser error types
        raise DatasetError(f"Could not read the file: {type(exc).__name__}.", 422)
    if len(rows) > MAX_ROWS + 50:
        raise DatasetError(f"Files can have up to {MAX_ROWS:,} rows.", 413)
    start = ngdata.find_header_row(rows)
    header = [str(c).strip() for c in rows[start]] if rows else []
    body = rows[start + 1:]
    width = max([len(header)] + [len(r) for r in body]) if rows else 0
    if width == 0:
        raise DatasetError("The file has no rows.", 422)
    header += [""] * (width - len(header))
    body = [[str(c).strip() for c in r] + [""] * (width - len(r)) for r in body]
    df = pd.DataFrame(body, columns=list(range(width)), dtype=object)
    df = df.replace("", pd.NA).dropna(how="all")
    # Columns with no name and no values (trailing commas) are dropped.
    keep = [i for i in range(width) if header[i] or df[i].notna().any()]
    df = df[keep]
    header = [header[i] or f"column_{i + 1}" for i in keep]
    if df.empty or len(df.columns) == 0:
        raise DatasetError("The file has no rows.", 422)
    if len(df.columns) > MAX_COLUMNS:
        raise DatasetError(f"Files can have up to {MAX_COLUMNS} columns.", 422)
    if len(df) > MAX_ROWS:
        raise DatasetError(f"Files can have up to {MAX_ROWS:,} rows.", 413)
    df.columns = _unique_columns(header)
    df = df.reset_index(drop=True)
    df.attrs["header_row"] = start
    return df


def _to_number(series: pd.Series) -> pd.Series:
    """Naira amounts as numbers: 2,500, N2,500, ₦2,500.50, (4,000), 15k, 1.5m, 2,500.00 CR."""
    return pd.to_numeric(series.map(lambda v: ngdata.amount(v) if isinstance(v, str) else v), errors="coerce")


def _to_date(series: pd.Series) -> pd.Series:
    """Dates read with one day/month order for the whole column (day first unless the column says
    otherwise), as YYYY-MM-DD text."""
    values = list(series)
    dates, _, _ = ngdata.parse_dates(values)
    return pd.Series([d.isoformat() if d else pd.NA for d in dates], index=series.index, dtype="string")


def _looks_like_ids(present: pd.Series) -> bool:
    """Phone numbers and codes with a leading zero are labels, not amounts."""
    if present.map(lambda v: bool(ngdata.nigerian_mobile(v))).mean() >= 0.95:
        return True
    return bool(present.str.fullmatch(r"0\d+").mean() >= 0.5)


def infer_types(df: pd.DataFrame) -> tuple[pd.DataFrame, Dict[str, str]]:
    """Convert columns to number, date (YYYY-MM-DD text) or text. 95% of values must agree.

    Columns of Nigerian mobile numbers are kept as text in one form (+234...), so the same
    customer written three ways is one value.
    """
    out = pd.DataFrame(index=df.index)
    types: Dict[str, str] = {}
    notes: List[str] = []
    for col in df.columns:
        s = df[col].astype("string").str.strip()
        present = s.dropna()
        present = present[present != ""]
        if present.empty:
            out[col] = s
            types[col] = "text"
            continue
        if _looks_like_ids(present):
            phones = s.map(lambda v: (ngdata.nigerian_mobile(v) or v) if isinstance(v, str) else v)
            out[col] = phones.astype("string")
            types[col] = "text"
            continue
        nums = _to_number(present)
        if nums.notna().mean() >= 0.95:
            out[col] = _to_number(s)
            types[col] = "number"
            continue
        dates = _to_date(present)
        if dates.notna().mean() >= 0.95:
            out[col] = _to_date(s)
            types[col] = "date"
            order, sure = ngdata.date_order(list(present))
            if not sure:
                notes.append(f"Dates in {col} were read day first (03/04 is 3 April). If they are month first, "
                             "save the file with dates written like 2026-04-03 and upload it again.")
            elif order == "mdy":
                notes.append(f"Dates in {col} are written month first (like 12/29/2026), so they were read that way.")
            continue
        out[col] = s
        types[col] = "text"
    out.attrs["notes"] = notes
    return out, types


# ---- storage -------------------------------------------------------------------------------
@contextmanager
def _writer(db_path: Path):
    conn = sqlite3.connect(db_path, timeout=10.0)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_tables(db_path: Path) -> List[str]:
    with sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True) as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    return [r[0] for r in rows]


def has_demo_data(db_path: Path) -> bool:
    return set(DEMO_TABLES).issubset(set(list_tables(db_path)))


def table_columns(db_path: Path, table: str) -> List[Dict[str, Any]]:
    if not is_identifier(table):
        raise DatasetError("Unknown table.", 404)
    with sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True) as conn:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] if rows else 0
    return [{"name": r[1], "sql_type": r[2], "rows": count} for r in rows]


def store_table(db_path: Path, name: str, df: pd.DataFrame, types: Dict[str, str]) -> Dict[str, Any]:
    table = clean_identifier(name, fallback="data")
    if not is_identifier(table):
        raise DatasetError("Use letters, numbers and underscores for the dataset name.", 422)
    existing = list_tables(db_path)
    if table in DEMO_TABLES and has_demo_data(db_path):
        raise DatasetError("That name is used by the demo data. Pick another or remove the demo data first.", 409)
    if table not in existing and len(existing) >= MAX_TABLES:
        raise DatasetError(f"A workspace can hold up to {MAX_TABLES} datasets.", 409)
    sql_types = {c: ("REAL" if t == "number" else "TEXT") for c, t in types.items()}
    with _writer(db_path) as conn:
        df.to_sql(table, conn, if_exists="replace", index=False, dtype=sql_types, chunksize=5000)
    return {"table": table, "rows": int(len(df)), "columns": [{"name": c, "type": types[c]} for c in df.columns]}


def drop_table(db_path: Path, table: str) -> None:
    if not is_identifier(table) or table not in list_tables(db_path):
        raise DatasetError("No dataset with that name.", 404)
    with _writer(db_path) as conn:
        conn.execute(f"DROP TABLE {table}")


def remove_demo_data(db_path: Path) -> List[str]:
    present = [t for t in DEMO_TABLES if t in list_tables(db_path)]
    with _writer(db_path) as conn:
        for t in present:
            conn.execute(f"DROP TABLE {t}")
    with sqlite3.connect(db_path) as conn:
        conn.execute("VACUUM")
    return present


# ---- definitions ---------------------------------------------------------------------------
def definitions_path(data_dir: Path) -> Path:
    return data_dir / "definitions.json"


def load_definitions(data_dir: Path) -> Dict[str, Any]:
    path = definitions_path(data_dir)
    if not path.exists():
        return {"status": "none", "tables": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def save_definitions(data_dir: Path, definitions: Dict[str, Any]) -> None:
    path = definitions_path(data_dir)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(definitions, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _label(col: str) -> str:
    return col.replace("_", " ").strip()


def draft_table_definition(db_path: Path, table: str, types: Dict[str, str]) -> Dict[str, Any]:
    """Guess measures, dimensions and the date column from the stored table."""
    measures: Dict[str, Any] = {}
    dimensions: Dict[str, Any] = {}
    date_column: Optional[str] = None
    order_column: Optional[str] = None
    latest: Optional[str] = None
    with sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True) as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for col, kind in types.items():
            if order_column is None and kind != "date" and _ORDER_HINTS.search(col) and (_ID_HINTS.search(col) or kind == "text"):
                order_column = col
            distinct = conn.execute(f"SELECT COUNT(DISTINCT {col}) FROM {table}").fetchone()[0]
            if kind == "date":
                if date_column is None:
                    date_column = col
                    latest = conn.execute(f"SELECT MAX({col}) FROM {table}").fetchone()[0]
                continue
            if _ID_HINTS.search(col) or (distinct == total and total > 20 and kind != "number"):
                continue  # identifiers and free text are neither amounts nor categories
            if kind == "number":
                agg = "avg" if any(h in col for h in _AVG_HINTS) else "sum"
                measures[col] = {"column": col, "agg": agg, "label": _label(col), "synonyms": []}
            elif distinct <= MAX_DIMENSION_VALUES:
                values = [
                    r[0]
                    for r in conn.execute(
                        f"SELECT {col} FROM {table} WHERE {col} IS NOT NULL GROUP BY {col} "
                        f"ORDER BY COUNT(*) DESC LIMIT {MAX_DIMENSION_VALUES}"
                    )
                ]
                dimensions[col] = {"column": col, "label": _label(col), "synonyms": [], "values": values}
    suggest_synonyms(measures, dimensions)
    return {
        "rows": int(total),
        "date_column": date_column,
        "order_column": order_column,
        "latest_date": latest,
        "measures": measures,
        "dimensions": dimensions,
    }


# Everyday words business owners use for common columns. The draft suggests them; the owner
# can remove any before confirming. Each word goes to at most one column per dataset.
_MONEY_COLUMN = re.compile(r"amount|revenue|sales|total|value|turnover|takings|income")
_COUNT_COLUMN = re.compile(r"qty|quantity|units|pieces|volume|count")
_MONEY_WORDS = ["sales", "revenue", "takings", "turnover", "money", "income", "sell", "sold", "selling",
                "make", "made", "earn", "earned", "earning", "earnings", "grossing"]
_COUNT_WORDS = ["units", "quantity", "items", "pieces", "qty"]
_DIMENSION_WORDS = [
    (re.compile(r"branch|store|shop|outlet|location"), ["branch", "store", "shop", "outlet", "location"]),
    (re.compile(r"product|item|sku"), ["product", "item", "sku"]),
    (re.compile(r"categor"), ["category"]),
    (re.compile(r"customer|client"), ["customer", "client"]),
    (re.compile(r"region|state|city|area"), ["region", "state", "city", "area"]),
    (re.compile(r"channel"), ["channel"]),
    (re.compile(r"staff|cashier|agent|rep"), ["staff", "cashier", "sales rep"]),
]
_STOP_PARTS = {"ngn", "usd", "naira", "the", "and", "of", "no", "id", "code", "num"}


def suggest_synonyms(measures: Dict[str, Any], dimensions: Dict[str, Any]) -> None:
    taken = set()
    for entry in list(measures.values()) + list(dimensions.values()):
        taken.add(entry["label"].lower())
        taken.add(entry["column"].replace("_", " "))

    def give(entry: Dict[str, Any], words: List[str]) -> None:
        for w in words:
            if w not in taken:
                entry["synonyms"].append(w)
                taken.add(w)

    # Single words from multi-word column names: "amount_ngn" can be asked about as "amount".
    for entry in list(measures.values()) + list(dimensions.values()):
        parts = [p for p in entry["column"].split("_") if len(p) >= 3 and p not in _STOP_PARTS]
        if len(parts) >= 1 and parts[0] != entry["column"]:
            give(entry, parts[:1])
    money = next((m for m in measures.values() if _MONEY_COLUMN.search(m["column"])), None)
    if money is None and len(measures) == 1:
        money = next(iter(measures.values()))
    if money is not None:
        give(money, _MONEY_WORDS)
    count = next((m for m in measures.values() if _COUNT_COLUMN.search(m["column"]) and m is not money), None)
    if count is not None:
        give(count, _COUNT_WORDS)
    for pattern, words in _DIMENSION_WORDS:
        dim = next((d for d in dimensions.values() if pattern.search(d["column"])), None)
        if dim is not None:
            give(dim, words)


def draft_after_upload(data_dir: Path, db_path: Path, table: str, types: Dict[str, str]) -> Dict[str, Any]:
    defs = load_definitions(data_dir)
    defs.setdefault("tables", {})[table] = draft_table_definition(db_path, table, types)
    defs["status"] = "draft"
    save_definitions(data_dir, defs)
    return defs


def _clean_words(items: Any, limit: int, max_len: int) -> List[str]:
    if not isinstance(items, list):
        raise DatasetError("Synonyms must be a list of words.", 422)
    out = []
    for w in items[:limit]:
        w = " ".join(str(w).split()).lower()
        if 1 <= len(w) <= max_len:
            out.append(w)
    return out


def validate_definitions(db_path: Path, proposed: Dict[str, Any]) -> Dict[str, Any]:
    """Check an edited draft against the real tables; return a clean copy (status draft)."""
    if not isinstance(proposed, dict) or not isinstance(proposed.get("tables"), dict):
        raise DatasetError("Send {\"tables\": {...}}.", 422)
    real = set(list_tables(db_path))
    clean: Dict[str, Any] = {"status": "draft", "tables": {}}
    for table, t in proposed["tables"].items():
        if not is_identifier(table) or table not in real or not isinstance(t, dict):
            raise DatasetError(f"Unknown dataset: {table!r}.", 422)
        cols = {c["name"] for c in table_columns(db_path, table)}
        date_col = t.get("date_column")
        if date_col is not None and date_col not in cols:
            raise DatasetError(f"{table}: date column {date_col!r} doesn't exist.", 422)
        order_col = t.get("order_column")
        if order_col is not None and order_col not in cols:
            raise DatasetError(f"{table}: order column {order_col!r} doesn't exist.", 422)
        entry: Dict[str, Any] = {
            "rows": t.get("rows"),
            "date_column": date_col,
            "order_column": order_col,
            "latest_date": None,
            "measures": {},
            "dimensions": {},
        }
        if date_col:
            with sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True) as conn:
                entry["latest_date"] = conn.execute(f"SELECT MAX({date_col}) FROM {table}").fetchone()[0]
        for kind in ("measures", "dimensions"):
            items = t.get(kind) or {}
            if not isinstance(items, dict):
                raise DatasetError(f"{table}: {kind} must be an object.", 422)
            for key, item in items.items():
                if not is_identifier(key) or not isinstance(item, dict):
                    raise DatasetError(f"{table}: {key!r} must use letters, numbers and underscores.", 422)
                col = item.get("column")
                if col not in cols:
                    raise DatasetError(f"{table}.{key}: column {col!r} doesn't exist.", 422)
                label = " ".join(str(item.get("label") or _label(key)).split())[:60]
                cleaned: Dict[str, Any] = {
                    "column": col,
                    "label": label,
                    "synonyms": _clean_words(item.get("synonyms", []), 20, 40),
                }
                if kind == "measures":
                    agg = str(item.get("agg", "sum")).lower()
                    if agg not in ("sum", "avg", "min", "max"):
                        raise DatasetError(f"{table}.{key}: agg must be sum, avg, min or max.", 422)
                    cleaned["agg"] = agg
                else:
                    with sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True) as conn:
                        cleaned["values"] = [
                            r[0]
                            for r in conn.execute(
                                f"SELECT {col} FROM {table} WHERE {col} IS NOT NULL GROUP BY {col} "
                                f"ORDER BY COUNT(*) DESC LIMIT {MAX_DIMENSION_VALUES}"
                            )
                        ]
                entry[kind][key] = cleaned
        clean["tables"][table] = entry
    return clean


def confirm_definitions(data_dir: Path) -> Dict[str, Any]:
    defs = load_definitions(data_dir)
    if not defs.get("tables"):
        raise DatasetError("Upload a dataset before confirming definitions.", 409)
    defs["status"] = "confirmed"
    save_definitions(data_dir, defs)
    return defs


def forget_table(data_dir: Path, table: str) -> None:
    defs = load_definitions(data_dir)
    if table in defs.get("tables", {}):
        del defs["tables"][table]
        if not defs["tables"]:
            defs["status"] = "none"
        save_definitions(data_dir, defs)


def update_definitions_after_load(
    data_dir: Path, db_path: Path, table: str, types: Dict[str, str]
) -> Dict[str, Any]:
    """After an upload or refresh: keep confirmed meanings when every column they use is still there.

    Otherwise the table gets a fresh draft and the workspace goes back to draft.
    """
    defs = load_definitions(data_dir)
    current = defs.get("tables", {}).get(table)
    if defs.get("status") == "confirmed" and current:
        used = {current.get("date_column")} if current.get("date_column") else set()
        for kind in ("measures", "dimensions"):
            used |= {item["column"] for item in (current.get(kind) or {}).values()}
        if used.issubset(set(types)):
            fresh = draft_table_definition(db_path, table, types)
            current["rows"] = fresh["rows"]
            if current.get("date_column"):
                with sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True) as conn:
                    current["latest_date"] = conn.execute(
                        f"SELECT MAX({current['date_column']}) FROM {table}"
                    ).fetchone()[0]
            for item in (current.get("dimensions") or {}).values():
                with sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True) as conn:
                    item["values"] = [
                        r[0]
                        for r in conn.execute(
                            f"SELECT {item['column']} FROM {table} WHERE {item['column']} IS NOT NULL "
                            f"GROUP BY {item['column']} ORDER BY COUNT(*) DESC LIMIT {MAX_DIMENSION_VALUES}"
                        )
                    ]
            save_definitions(data_dir, defs)
            return defs
    return draft_after_upload(data_dir, db_path, table, types)
