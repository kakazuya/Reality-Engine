"""Lookup over the one presentation store (deck_store.py). Reads only; an edit here rewrites no presentation."""

from __future__ import annotations

from collections.abc import Iterator
import sqlite3
import zlib

from reality_engine.scripts import deck_answer_store as answers

ranked = answers.ranked_in_deck


def _cutoff(as_of: str | None) -> str:
    return "9999" if not as_of else as_of if "T" in as_of else as_of + "T23:59:59"


def _filings(db: sqlite3.Connection, sha: str, until: str) -> Iterator[str]:
    yield sha
    while row := db.execute("SELECT new_sha256 FROM replaced_by WHERE sha256=? AND from_known_at<=?", (sha, until)).fetchone():
        sha = row[0]
        yield sha


def live_sha(db: sqlite3.Connection, sha: str, as_of: str | None = None) -> str:
    """The latest filing by the cutoff, whether or not it has been read."""
    return list(_filings(db, sha, _cutoff(as_of)))[-1]


def best_pages(db: sqlite3.Connection, question: str, sha: str, k: int = 3) -> list[int]:
    """The same joined ranking as deck_answer_store.pages."""
    return answers.pages(db, question, sha, k, unified=True)


def evidence(db: sqlite3.Connection, question: str, sha: str, k: int = 5, facts: int = 12, as_of: str | None = None) -> dict:
    """{'sha256', 'pages': [...best first, then at most 2 more by text], 'facts': [dict], 'text': {page: {'heading','source','text'}}}.
    Use the latest stored revision filed by the cutoff. Flag a newer, unread filing."""
    until = _cutoff(as_of)
    filings = list(_filings(db, sha, until))
    for chosen in reversed(filings):
        row = db.execute("SELECT known_at FROM deck WHERE sha256=?", (chosen,)).fetchone()
        if row and (not as_of or (row[0] and row[0] <= until)):
            break
    else:
        return {"sha256": filings[-1], "pages": [], "facts": [], "text": {}}
    unread = chosen != filings[-1]
    best, ids = answers.select_evidence(db, question, chosen, k, facts, unified=True)
    col = ["fact_id", "page", "read_source", "metric", "amount", "unit", "period", "basis", "entity", "series", "region",
           "qualifiers", "measure_id", "period_type", "period_end", "basis_value", "scope_value", "scope_name", "nature", "check_result"]
    if "figure_seen" in {r[1] for r in db.execute("PRAGMA table_info(fact)")}:
        col.append("figure_seen")
    marks = ",".join("?" * len(ids))
    rows = {r[0]: dict(zip(col, r)) for r in db.execute(f"SELECT {','.join(col)} FROM presentation_fact_all WHERE fact_id IN ({marks})", ids)}
    for i, period, scope, basis in db.execute(
            f"SELECT id,period_reason,scope_reason,basis_source FROM fact WHERE id IN ({marks})", ids):
        if i in rows:
            for key, reason in (("period_reason", period), ("scope_reason", scope), ("basis_reason", basis if (basis or "").startswith("unsettled:") else None)):
                if reason:
                    rows[i][key] = reason
    for i, status, why in db.execute(f"SELECT id,reader_status,uncertainty FROM fact WHERE id IN ({marks})", ids):
        if i in rows:
            rows[i].update(reader_status=status, uncertainty=why)
    text = {}
    for p in best:
        head, source, blob = db.execute("SELECT p.heading,p.source,p.text FROM deck d JOIN page p ON p.deck_id=d.id WHERE d.sha256=? AND p.page=?", (chosen, p)).fetchone()
        text[p] = {"heading": head or "", "source": source, "text": zlib.decompress(blob).decode("utf-8")}
    return {"sha256": chosen, "newer_revision_unread": unread, "pages": best, "facts": [answers.mark_figure(rows[i]) for i in ids if i in rows], "text": text}
