"""Exact symbol history shared by SQLite planners and the DuckDB tools."""
from __future__ import annotations

from bisect import bisect_right
from datetime import date
from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Any, Callable, Iterable

ISIN = re.compile(r"IN[A-Z0-9]{9}[0-9]")
ReadRows = Callable[[str, tuple], Iterable[Any]]


@lru_cache(maxsize=1)
def _calendar():
    try:
        data = json.loads((Path(__file__).resolve().parents[1] / "data/exchange_calendar.json")
                          .read_text(encoding="utf8"))
        sessions = tuple(data["sessions"])
        if data["exchange"] == "NSE" and sessions and sessions == tuple(sorted(set(sessions))):
            return sessions, data["covers_through"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return (), ""


def _closed_edge(read: ReadRows, key: str, day: str) -> list[dict]:
    """Only a closed day immediately beyond the complete NSE history is eligible."""
    sessions, through = _calendar()
    i = bisect_right(sessions, day)
    if not i or day > through or sessions[i - 1] == day:
        return []
    previous = sessions[i - 1]
    last = next(iter(read("SELECT max(last_date) AS final FROM symbol_isin_history "
                          "WHERE exchange='NSE'", ())), None)
    if last is None or (last[0] if isinstance(last, tuple) else last["final"]) != previous:
        return []
    return [r for r in _direct(read, key, previous) if r["exchange"] == "NSE"]


def windows(read: ReadRows, key: str, day: str, *, start: str | None = None,
            dates: list[str] | None = None) -> list[dict]:
    """Use exact master aliases only when the exchange ticker has no dated hit."""
    key = key.strip().upper()

    def proof(value: str) -> list[dict]:
        return _direct(read, value, day, start=start, dates=dates)

    direct = proof(key)
    if direct or not key or ISIN.fullmatch(key) or key.isdigit():
        return direct
    # A competing or partial ticker history is a refusal, never an alias lookup.
    first, last = (min(dates), max(dates)) if dates else (start or day, day)
    if any(read("SELECT 1 FROM symbol_isin_history WHERE upper(symbol)=? "
                "AND first_date<=? AND last_date>=? LIMIT 1", (key, last, first))):
        return []
    labels = [key + suffix for suffix in ("", " LTD", " LTD.", " LIMITED", " LIMITED.", " LT")]
    try:
        rows = list(read("SELECT isin, bse_symbol, bse_code FROM security_master "
                         "WHERE upper(bse_symbol)=? OR upper(name) IN (?,?,?,?,?,?) LIMIT 101",
                         (key, *labels)))
    except Exception:
        # Some pilot fixtures and older stores lack the optional master.
        return []
    try:
        rows.extend(read("SELECT isin, bse_symbol, sc_code AS bse_code FROM bse_master WHERE upper(bse_symbol)=? "
                         "OR (isin LIKE 'INE%' AND substr(isin,8,2)='01' "
                         "AND upper(name) IN (?,?,?,?,?,?)) LIMIT 101", (key, *labels)))
    except Exception:
        pass  # Some SQLite panels carry only security_master.
    if len(rows) > 100:
        return []
    owners = {}
    for row in rows:
        isin, ticker, code = row if isinstance(row, tuple) else (row["isin"], row["bse_symbol"], row["bse_code"])
        if not isin or not ISIN.fullmatch(isin) or isin in owners:
            continue
        evidence = proof(isin)
        if str(ticker or "").upper() == key:
            # A master can retain a retired ISIN. Follow only its own BSE
            # code and require proven ordinary-equity continuity on a re-key.
            if not code or not str(code).isdigit():
                continue
            evidence = [r for r in proof(str(code)) if r["exchange"] == "BSE"]
            if not evidence:
                continue
            owner = evidence[0]["isin"]
            if owner != isin and owner not in filing_history(read, isin):
                continue
            isin = owner
        if evidence:
            owners[isin] = evidence
    return next(iter(owners.values())) if len(owners) == 1 else []


def _direct(read: ReadRows, key: str, day: str, *, start: str | None = None,
            dates: list[str] | None = None) -> list[dict]:
    """Require one ISIN throughout the inclusive interval or on every listed day.

    A repeated observation of the same mapping adds no ambiguity. Neither a
    missing endpoint nor a gap between observations proves continued use.
    """
    key = key.strip().upper()
    end = date.fromisoformat(day)
    begin = date.fromisoformat(start) if start else end
    wanted = {date.fromisoformat(d) for d in dates} if dates else set()
    if wanted:
        begin, end = min(wanted), max(wanted)
    if not key or begin > end:
        return []
    column = "isin" if ISIN.fullmatch(key) else "upper(symbol)"
    sql = ("SELECT exchange, symbol, isin, first_date, last_date FROM symbol_isin_history "
           f"WHERE {column} = ? AND exchange IN ('NSE','BSE') "
           "AND first_date <= ? AND last_date >= ? ORDER BY first_date, last_date LIMIT 4097")
    hits = []
    through = begin.toordinal() - 1
    covered = set()
    for index, row in enumerate(read(sql, (key, end.isoformat(), begin.isoformat()))):
        if index >= 4096:
            return []
        if isinstance(row, tuple):
            row = dict(zip(("exchange", "symbol", "isin", "first_date", "last_date"), row))
        first = date.fromisoformat(str(row["first_date"]))
        last = date.fromisoformat(str(row["last_date"]))
        if wanted:
            overlap = {d for d in wanted if first <= d <= last}
            if not overlap:
                continue
            covered.update(overlap)
        elif first.toordinal() > through + 1:
            return []
        through = max(through, last.toordinal())
        if not ISIN.fullmatch(str(row["isin"])) or not row["symbol"] or first > last:
            return []
        hits.append(dict(row))
    if not hits and not start and not dates:
        return _closed_edge(read, key, day)
    if through < end.toordinal() or covered != wanted or len({r["isin"] for r in hits}) != 1:
        return []
    return hits


def filing_history(read: ReadRows, isin: str) -> dict[str, str]:
    """First observed day by storage key. Never expand a trading identity.

    A satellite may re-key its entire filing archive. Require the same issuer
    and ordinary-equity class, a common exchange ticker and disjoint tenures.
    A rename alone (same ISIN) needs no extra filing key.
    """
    if not ISIN.fullmatch(isin) or isin[7:9] != "01":
        return {}
    rows = read(
        "SELECT exchange, symbol, isin, min(first_date) AS first_date, max(last_date) AS last_date "
        "FROM symbol_isin_history WHERE substr(isin,1,9)=? AND exchange IN ('NSE','BSE') "
        "GROUP BY exchange, symbol, isin LIMIT 4097", (isin[:9],))
    groups = {}
    for i, r in enumerate(rows):
        if i >= 4096:
            return {}
        if isinstance(r, tuple):
            r = dict(zip(("exchange", "symbol", "isin", "first_date", "last_date"), r))
        if not r["symbol"] or not ISIN.fullmatch(r["isin"]):
            continue
        first, last = r["first_date"], r["last_date"]
        if not first or not last or first > last:
            return {}
        groups.setdefault((r["exchange"], r["symbol"]), []).append((first, last, r["isin"]))
    result = {}
    for spans in groups.values():
        if not any(k == isin for _, _, k in spans):
            continue
        spans.sort()
        if any(a[1] >= b[0] for a, b in zip(spans, spans[1:])):
            continue
        for first, _, key in spans:
            result[key] = min(result.get(key, first), first)
    return result


def nse_owner(symbol: str, day: str, table: str = "symbol_isin_history") -> str:
    """Scalar SQL for symbol-only source rows. Check all owners before filtering to a target."""
    return (f"(SELECT CASE WHEN COUNT(DISTINCT h.isin)=1 AND COUNT(h.isin)=COUNT(*) "
            f"THEN MIN(h.isin) END FROM {table} h WHERE h.exchange='NSE' "
            f"AND h.symbol={symbol} AND {day} BETWEEN h.first_date AND h.last_date)")
