"""One rule for "old and new ISIN of one company" (WF-01, 2026-12-08).

An Indian equity ISIN is ``INE`` + 4-character issuer + 2-digit security type + serial + check digit. A split or a
face-value change moves the serial, never the first 7 characters, and the price layer already defines a company as
those 7 (``build_truth_snapshot.py``, ``entity_id``). Matching therefore goes by issuer code and never by symbol: two
companies that used one symbol have different issuer codes and stay apart. Demerged companies get a new issuer code.
"""
from __future__ import annotations

import re

EQUITY_ISIN = re.compile(r"INE[A-Z0-9]{4}[0-9]{2}[A-Z0-9]{2}[0-9]")
EQUITY_ISIN_RE = f"^{EQUITY_ISIN.pattern}$"          # for DuckDB regexp_matches
# The company's current ISIN = the ISIN of its issuer seen latest in symbol_isin_history. Same order in SQL and Python.
CURRENT_ISIN_SQL = (
    "SELECT substr(isin, 1, 7) AS issuer, arg_max(isin, concat_ws('|', last_date, first_date, isin)) AS isin "
    "FROM symbol_isin_history WHERE isin IS NOT NULL GROUP BY 1"
)


def current_isins(rows) -> dict[str, str]:
    """``rows`` of (isin, first_date, last_date) from symbol_isin_history -> {issuer: current ISIN}."""
    best: dict[str, tuple[str, str, str]] = {}
    for isin, first, last in rows:
        if not isin:
            continue
        key = (str(last), str(first), isin)
        if key > best.get(isin[:7], ("", "", "")):
            best[isin[:7]] = key
    return {issuer: key[2] for issuer, key in best.items()}


def isin_bounds(isin: str) -> tuple[str, str]:
    """(low, high) for ``col >= ? AND col <= ?``: every ISIN of the same company, or only ``isin`` if not equity.

    A range, not substr(), so the index on the ISIN column still serves the query.
    """
    text = str(isin or "")
    if EQUITY_ISIN.fullmatch(text):
        return text[:7], text[:7] + "~"
    return text, text


def isin_entity_sql(con) -> str:
    """SELECT (isin, entity_id) mapping every ISIN of a company to it, for the DuckDB snapshot open on ``con``.

    Snapshots built since WF-01 carry the ``isin_entity`` table. Older, frozen snapshots do not, and keep their original
    join (only the ISINs that have price rows), so results computed on them do not change.
    """
    found = con.execute("SELECT 1 FROM information_schema.tables WHERE table_name = 'isin_entity' LIMIT 1").fetchone()
    if found:
        return "SELECT isin, entity_id FROM isin_entity"
    return "SELECT isin, any_value(entity_id) AS entity_id FROM px_daily WHERE isin IS NOT NULL GROUP BY isin"
