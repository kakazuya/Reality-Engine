"""Which annual report the live lookups may answer from, shared by the FACTS and EVIDENCE planners.

Reads the side database built by ``reality_engine.scripts.ar_side`` (never builds it here, never opens
``ar_facts.db``).  When it is older than ``ar_facts.db`` it warns and still serves ISIN chains and
company-year records.
"""
from __future__ import annotations

import os
import re
import sqlite3
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from reality_engine.db.readonly import connect_ro
from reality_engine.scripts import ar_side

from .ctx import default_root

UNAVAILABLE = ("annual report check not available (side database missing or unreadable): "
               "report kind and one report per year were not checked")
STALE = ("annual report side database is older than ar_facts.db "
         "(serving ISIN chains and company-year records)")
TOPIC_NOTE = "a label is only a topic; the quote decides whether it is so"

_YES_NO_VALUES = {"yes", "no", "nil", "not applicable"}
_EMPTY_VALUES = {"", "null", "none", "na", "n.a"} | _YES_NO_VALUES
_NEG_HINT = re.compile(
    r"\b(?:not|no|nil|none|neither|never|without|except\w*|other\s+than|exempt\w*|(?:un|non)-?[a-z]{2,})\b|n't\b",
    re.I,
)


def is_yes_no_fact(value: Any, value_raw: Any = None) -> bool:
    """True for a label without a value, or value Yes/No/Nil/Not applicable."""
    raw = re.sub(r"\s+", " ", str(value_raw or "").strip().lower()).rstrip(".")
    if raw in _YES_NO_VALUES:
        return True
    return value is None and raw in _EMPTY_VALUES


def quote_has_negation(quote: str | None) -> bool:
    """Hint computed at read time: True if the quote has any negating or exempting word."""
    return bool(quote and _NEG_HINT.search(quote))


def format_topic(topic: str, quote: str, doc_id: Any, page: Any = None) -> str:
    """Format a yes/no style fact as topic plus its full stored quote, document and page."""
    where = f"doc {doc_id}, p{page}" if page is not None else f"doc {doc_id}"
    return f'topic: {topic} | "{quote}" ({where})'


def has_value_raw(ctx: Any) -> bool:
    """Whether ``ar_facts`` carries a ``value_raw`` column (legacy test fixtures may omit it)."""
    key = ("ar_facts_has_value_raw", str(getattr(ctx, "root", "")))
    if hasattr(ctx, "cache_get"):
        cached = ctx.cache_get(key)
        if cached is not None:
            return bool(cached)
    found = False
    try:
        rows = ctx.rows("ar_facts", "PRAGMA table_info(ar_facts)")
        found = any(str(r.get("name") or "") == "value_raw" for r in rows)
    except Exception:
        found = False
    if hasattr(ctx, "cache_put"):
        ctx.cache_put(key, found)
    return found


def _side_path(root: Path) -> Path | None:
    override = os.environ.get("REALITY_AR_SIDE")
    if override:
        return Path(override)
    for name in (ar_side.OUT.name, "ar_side.db"):
        candidate = root / name
        if candidate.is_file():
            return candidate
    # the shared build belongs to the default data root, not to a fixture or another copy
    return ar_side.OUT if root.resolve() == default_root().resolve() else None


def _has_table(con: sqlite3.Connection, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


@contextmanager
def side_db(ctx: Any, notes: list[str] | None = None) -> Iterator[sqlite3.Connection | None]:
    """The side database (still served when older than ``ar_facts.db``, with a note)."""
    con = None
    try:
        root = Path(ctx.root)
        path = _side_path(root)
        if path is not None and path.is_file():
            con = connect_ro(path, timeout_s=10)
            con.execute("SELECT 1 FROM company_year, document LIMIT 1")
            try:
                ar = root / "ar_facts.db"
                wal = root / "ar_facts.db-wal"
                changed = ar.stat().st_mtime if ar.is_file() else 0.0
                if wal.is_file() and wal.stat().st_size:
                    changed = max(changed, wal.stat().st_mtime)
                if path.stat().st_mtime < changed:
                    add_note(notes, STALE)
            except OSError:
                pass
    except (OSError, sqlite3.Error):
        if con is not None:
            con.close()
        con = None
    try:
        yield con
    finally:
        if con is not None:
            con.close()


def equivalent_isins(side: sqlite3.Connection, isin: str, ctx: Any = None) -> list[str]:
    """``isin`` plus every old/new ISIN linked to it through ``isin_rekey_log`` (both ways)."""
    if not isin:
        return []
    use_side = _has_table(side, "isin_rekey")
    use_eq = False
    if ctx is not None and hasattr(ctx, "has_table"):
        try:
            use_eq = ctx.has_table("equity_intelligence", "isin_rekey_log")
        except Exception:
            use_eq = False
    out = [isin]
    seen = {isin}
    q: deque[str] = deque([isin])
    while q:
        cur = q.popleft()
        neighbors: list[str] = []
        if use_side:
            for old, new in side.execute(
                "SELECT old_isin, new_isin FROM isin_rekey WHERE old_isin=? OR new_isin=?", (cur, cur)
            ):
                if old:
                    neighbors.append(old)
                if new:
                    neighbors.append(new)
        if use_eq:
            try:
                for row in ctx.rows(
                    "equity_intelligence",
                    "SELECT old_isin, new_isin FROM isin_rekey_log WHERE old_isin=? OR new_isin=?",
                    (cur, cur),
                ):
                    if row.get("old_isin"):
                        neighbors.append(row["old_isin"])
                    if row.get("new_isin"):
                        neighbors.append(row["new_isin"])
            except Exception:
                pass
        for nxt in neighbors:
            if nxt not in seen:
                seen.add(nxt)
                out.append(nxt)
                q.append(nxt)
    return out


def _unknown_docs(side: sqlite3.Connection, isins: list[str], fy: int, as_of: str) -> list[int]:
    """Unknown-kind documents held for ``(isins, fy)`` filed on or before ``as_of``."""
    marks = ",".join("?" * len(isins))
    # company_year carries its document's isin and year: both lookups use an index, neither scans
    rows = side.execute(
        f"SELECT doc_id FROM document WHERE doc_id IN ("
        f"SELECT doc_id FROM document WHERE isin IN ({marks}) AND fiscal_year=? "
        f"UNION SELECT doc_id FROM company_year WHERE isin IN ({marks}) AND fiscal_year=?) "
        f"AND +kind='unknown' "
        f"AND (filed_at IS NULL OR filed_at='' OR substr(filed_at,1,10)<=?) "
        f"ORDER BY doc_id",
        (*isins, fy, *isins, fy, as_of),
    ).fetchall()
    return [r[0] for r in rows]


def counting(side: sqlite3.Connection, isin: str, as_of: str,
             years: list[int] | None = None, newest: bool = False,
             ctx: Any = None) -> tuple[list[int], str] | None:
    """``(doc_ids, note)`` of the counting reports known at ``as_of``."""
    isins = equivalent_isins(side, isin, ctx=ctx)
    marks = ",".join("?" * len(isins))
    listed_rows = side.execute(
        f"SELECT DISTINCT fiscal_year FROM company_year WHERE isin IN ({marks}) ORDER BY fiscal_year DESC",
        tuple(isins),
    ).fetchall()
    listed = [r[0] for r in listed_rows]
    if not listed:
        return None
    docs: list[int] = []
    used: list[int] = []
    matched_isins: set[str] = set()
    for fy in years or listed:
        r = side.execute(
            f"SELECT doc_id, isin FROM company_year WHERE isin IN ({marks}) AND fiscal_year=? "
            f"AND valid_from IS NOT NULL AND substr(valid_from,1,10)<=? "
            f"AND (valid_to IS NULL OR substr(valid_to,1,10)>?) "
            f"ORDER BY valid_from DESC, doc_id DESC LIMIT 1",
            (*isins, fy, as_of, as_of),
        ).fetchone()
        if r is not None:
            docs.append(r[0])
            used.append(fy)
            if r[1]:
                matched_isins.add(r[1])
            if newest and not years:
                break
    unknown_parts: list[str] = []
    if years:
        none = [fy for fy in years if fy not in used]
        plain_none: list[int] = []
        for fy in none:
            uids = _unknown_docs(side, isins, fy, as_of)
            if uids:
                label = ", ".join(str(u) for u in uids)
                unknown_parts.append(
                    f"a document is held for FY{fy} (doc {label}) "
                    f"but could not be confirmed as the annual report"
                )
            else:
                plain_none.append(fy)
        parts: list[str] = list(unknown_parts)
        if plain_none:
            parts.append("no counting annual report for " + ", ".join(f"FY{y}" for y in plain_none) + f" known at {as_of}")
        if used and not none:
            parts.append("annual report facts from the one counting report of " + ", ".join(f"FY{y}" for y in used))
        elif used:
            parts.append("annual report facts from " + ", ".join(f"FY{y}" for y in used))
        note = "; ".join(parts)
    elif not docs:
        for fy in listed:
            uids = _unknown_docs(side, isins, fy, as_of)
            if uids:
                label = ", ".join(str(u) for u in uids)
                unknown_parts.append(
                    f"a document is held for FY{fy} (doc {label}) "
                    f"but could not be confirmed as the annual report"
                )
        note = "; ".join(unknown_parts) if unknown_parts else f"no counting annual report known at {as_of}"
    elif newest:
        note = f"annual report facts from the FY{used[0]} report (newest counting report known at {as_of})"
    else:
        note = "annual report facts from the counting report of each year"
    rekeyed = sorted(i for i in matched_isins if i != isin)
    if rekeyed:
        note += f" (ISIN {isin} matched through {', '.join(rekeyed)})"
    return docs, note


def skip_reason(side: sqlite3.Connection, isin: str, doc_id: int, ctx: Any = None) -> str | None:
    """Why a named document must not be used for ``isin``, or ``None`` if allowed."""
    eq_isins = set(equivalent_isins(side, isin, ctx=ctx))
    doc = side.execute("SELECT isin, kind FROM document WHERE doc_id=?", (doc_id,)).fetchone()
    if doc is not None:
        doc_isin, kind = doc[0], doc[1]
        if kind not in (None, "annual_report", "unknown"):
            return f"wrong kind: {kind}"
        if doc_isin is not None and doc_isin not in eq_isins:
            return f"wrong company (document belongs to {doc_isin})"
    if eq_isins:
        marks = ",".join("?" * len(eq_isins))
        cy = side.execute(
            f"SELECT why_not FROM company_year WHERE isin IN ({marks}) AND doc_id=? "
            f"AND why_not LIKE 'wrong company%' LIMIT 1",
            (*eq_isins, doc_id),
        ).fetchone()
        if cy is not None:
            return str(cy[0])
    return None


def skipped(side: sqlite3.Connection, isin: str, doc_id: int, ctx: Any = None) -> bool:
    """A document that is never an annual report of this company (wrong kind or wrong company)."""
    return skip_reason(side, isin, doc_id, ctx=ctx) is not None


def add_note(notes: list[str] | None, note: str) -> None:
    if notes is not None and note not in notes:
        notes.append(note)
