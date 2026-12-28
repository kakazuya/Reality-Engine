"""Readers for broker export files dropped into the private folder.

Tolerant column mapping: headers are normalised and matched against synonym
lists for Zerodha (Kite) and Angel One style exports, so a renamed column
does not break the read. Unrecognised files report the columns found and
nothing else. Amounts stay in memory on this PC: summaries returned to
callers carry file names, kinds, dates and row counts only - never amounts,
and nothing here logs a row.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_DROP_DIR = Path("D:/RealityEngine/private_dashboard/drop")

_SYNONYMS: dict[str, tuple[str, ...]] = {
    "symbol": ("instrument", "symbol", "scrip", "scrip name", "stock symbol",
               "ticker", "company", "security"),
    "quantity": ("qty", "quantity", "shares", "no of shares", "number of shares"),
    "avg_cost": ("avg cost", "avg price", "average cost", "average price",
                 "buy average", "cost price"),
    "last_price": ("ltp", "last price", "current price", "close price", "price"),
    "current_value": ("net worth", "current value", "market value", "value"),
    "pnl": ("pnl", "profit and loss", "profit/loss", "net pnl", "total pnl",
            "p and l", "realised pnl", "unrealised pnl"),
    "day_change_pct": ("day chg", "day change", "change pct", "net chg"),
    "order_id": ("order id", "order no", "order number"),
    "order_status": ("order status", "status"),
    "trade_date": ("date", "trade date", "order date", "execution date"),
    "side": ("transaction type", "type", "buy/sell", "side"),
}


def _norm(header: str) -> str:
    text = header.strip().lower()
    text = text.replace("%", "").replace("(", " ").replace(")", " ")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


@dataclass
class BrokerFile:
    path_name: str
    kind: str  # holdings | pnl | orders | unknown
    recognised: bool
    columns_found: list[str] = field(default_factory=list)
    mapped: dict[str, str] = field(default_factory=dict)
    row_count: int = 0
    message: str = ""


@dataclass
class BrokerRows:
    kind: str
    source_file: str
    rows: list[dict]  # canonical keys only; local-memory use, never logged


def _map_columns(headers: list[str]) -> dict[str, str]:
    by_norm = {_norm(h): h for h in headers if h and h.strip()}
    mapped: dict[str, str] = {}
    for canonical, synonyms in _SYNONYMS.items():
        for syn in synonyms:
            if _norm(syn) in by_norm:
                mapped[canonical] = by_norm[_norm(syn)]
                break
    return mapped


def _kind_of(mapped: dict[str, str]) -> str:
    if "symbol" in mapped and "quantity" in mapped and (
        "avg_cost" in mapped or "last_price" in mapped or "current_value" in mapped
    ):
        return "holdings"
    if "order_id" in mapped or ("side" in mapped and "trade_date" in mapped
                                and "quantity" in mapped):
        return "orders"
    if "pnl" in mapped and "symbol" in mapped:
        return "pnl"
    if "pnl" in mapped:
        return "pnl"
    return "unknown"


def _read_table(path: Path) -> tuple[list[str], list[dict]]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        lines = text.splitlines()
        # Some exports carry preamble lines before the header row.
        start = 0
        for i, line in enumerate(lines[:10]):
            cells = next(csv.reader([line]), [])
            if _kind_of(_map_columns(cells)) != "unknown":
                start = i
                break
        reader = csv.DictReader(io.StringIO("\n".join(lines[start:])))
        headers = list(reader.fieldnames or [])
        return headers, [dict(r) for r in reader]
    if suffix in (".xlsx", ".xls"):
        try:
            import openpyxl
        except ImportError:
            raise ValueError("spreadsheet reader not available (openpyxl missing)")
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            ws = wb.active
            rows = list(ws.iter_rows(values_only=True))
        finally:
            wb.close()
        if not rows:
            return [], []
        headers = ["" if c is None else str(c) for c in rows[0]]
        body = []
        for values in rows[1:]:
            body.append({h: ("" if v is None else str(v))
                         for h, v in zip(headers, values)})
        return headers, body
    raise ValueError(f"unsupported file type: {suffix or '(none)'}")


def describe_file(path: str | Path) -> BrokerFile:
    """Classify one export file. Reports columns only, never amounts."""
    p = Path(path)
    try:
        headers, rows = _read_table(p)
    except Exception as exc:  # message carries no file contents
        return BrokerFile(p.name, "unknown", False,
                          message=f"file not recognised ({exc})")
    headers = [h for h in headers if h and str(h).strip()]
    mapped = _map_columns(headers)
    kind = _kind_of(mapped)
    recognised = kind != "unknown"
    message = "" if recognised else (
        "file not recognised, columns found: "
        + (", ".join(headers) if headers else "(none)")
    )
    return BrokerFile(p.name, kind, recognised, headers, mapped,
                      len(rows), message)


def read_broker_file(path: str | Path) -> BrokerRows:
    """Read rows under canonical keys. Local-memory use only: callers must
    not log, persist to the repo, or send these rows to a model."""
    p = Path(path)
    info = describe_file(p)
    if not info.recognised:
        raise ValueError(
            f"file not recognised, columns found: {', '.join(info.columns_found) or '(none)'}"
        )
    _headers, rows = _read_table(p)
    canonical = [
        {canon: row.get(original, "") for canon, original in info.mapped.items()}
        for row in rows
    ]
    return BrokerRows(kind=info.kind, source_file=p.name, rows=canonical)


def scan_drop_folder(folder: str | Path | None = None) -> list[BrokerFile]:
    """Summarise every file in the drop folder (names, kinds, counts only)."""
    root = Path(folder) if folder else DEFAULT_DROP_DIR
    if not root.exists():
        return []
    out = []
    for entry in sorted(root.iterdir(), key=lambda e: e.name.lower()):
        if entry.is_file() and not entry.name.startswith("~$"):
            out.append(describe_file(entry))
    return out
