"""Planner registry and the shared hop envelope.

Every planner is ``plan(slots, as_of, ctx) -> envelope``.  The envelope is the
same shape for all eight planners so ``answer.py`` (and the grading harness)
can treat a hop uniformly.  ``ok`` means "this hop answered its part of the
ask", ``na`` means "this hop does not apply to this question" (not a failure),
and an empty hop always carries ``nid_reason``.
"""
from __future__ import annotations

from typing import Any, Callable, Sequence

from reality_engine.db.dated_identity import filing_history, windows


def envelope(hop: str, *, ok: bool | None = None, na: bool = False,
             rows: Sequence[Any] = (), provenance: Sequence[Any] = (),
             pit: str | None = None, checked: Sequence[str] = (),
             degraded: Sequence[str] = (), detail: str | None = None,
             why: str | None = None, gap: str | None = None,
             nid_reason: str | None = None) -> dict[str, Any]:
    evidence = []
    for item in provenance:
        if isinstance(item, dict) and item.get("known_at"):
            evidence.append(f"{str(item['known_at'])[:10]}:{hop}:{item.get('ref') or ''}")
        elif isinstance(item, str) and len(item) >= 10:
            evidence.append(item)
    if not evidence:
        for item in rows:
            known = item.get("known_at") if isinstance(item, dict) else None
            if known:
                evidence.append(f"{str(known)[:10]}:{hop}:{item.get('ref') or item.get('doc_id') or ''}")
    empty = not rows
    if empty and not nid_reason and not na:
        nid_reason = detail or f"{hop}: no row survived the as_of filter"
    return {
        "hop": hop, "ok": False if na else (bool(ok) if ok is not None else False),
        "na": bool(na),
        "rows": list(rows), "provenance": list(provenance), "pit": pit,
        "checked": list(checked), "degraded": list(degraded),
        "detail": detail, "why": why, "gap": gap, "nid_reason": nid_reason,
        "empty": empty, "evidence": evidence[:8],
    }


def fmt_num(value: Any, unit: str = "") -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if abs(number) >= 1000:
        text = f"{number:,.0f}"
    elif abs(number) >= 10:
        text = f"{number:,.1f}"
    else:
        text = f"{number:,.2f}"
    return f"{text} {unit}".strip()


def identity_at(slots: dict[str, Any], ctx: Any, as_of: str, *, start: str | None = None) -> list[dict]:
    """Masters may describe an ISIN, but can never elect one for a symbol."""
    key = slots.get("symbol") or slots.get("isin")
    if not key:
        return []
    try:
        hits = windows(lambda sql, args: ctx.rows("equity_intelligence", sql, args),
                       str(key), as_of, start=start)
    except Exception:  # Missing or malformed history is not evidence.
        return []
    if hits and slots.get("isin") and hits[0]["isin"] != str(slots["isin"]).upper():
        return []
    return hits


def filing_keys(ctx: Any, isin: str) -> list[str]:
    """Only expand issued securities for filing reads, never for prices."""
    try:
        archive = filing_history(lambda sql, args: ctx.rows("equity_intelligence", sql, args), isin)
    except Exception:  # A missing optional mapping cannot authorise another key.
        return [isin]
    return list(dict.fromkeys([isin, *archive]))


def isin_of(slots: dict[str, Any], ctx: Any, as_of: str, *, start: str | None = None) -> str | None:
    if not slots.get("symbol") and slots.get("isin"):
        return str(slots["isin"])  # already keyed, no ticker conversion
    hits = identity_at(slots, ctx, as_of, start=start)
    return hits[0]["isin"] if hits else None


def terms_clause(terms: Sequence[str], columns: Sequence[str],
                 mode: str = "or") -> tuple[str, list[Any]]:
    """LIKE clause over ``columns`` for the asked terms (SQL, no Python filter)."""
    clean = [str(t).lower() for t in terms if str(t).strip()]
    if not clean:
        return "", []
    parts, params = [], []
    for term in clean:
        inner = " OR ".join(f"lower(COALESCE({col},'')) LIKE ?" for col in columns)
        parts.append(f"({inner})")
        params.extend([f"%{term}%"] * len(columns))
    joiner = " AND " if mode == "and" else " OR "
    return "(" + joiner.join(parts) + ")", params


def identity_symbols(ctx: Any, slots: dict[str, Any], isin: str | None, as_of: str) -> list[str]:
    return sorted({r["symbol"] for r in identity_at(slots, ctx, as_of)
                   if r["exchange"] == "NSE" and r["isin"] == isin})


def label_within(got: str | None, want: str | None) -> bool:
    """Is a row's own label inside the asked label?  ``Q4FY26`` sits in ``FY26``."""
    if not got or not want:
        return False
    if got == want:
        return True
    return want.startswith("FY") and got.startswith("Q") and got.endswith(want[2:])


def normalise_label(rows: Sequence[Any], want: str | None) -> None:
    """Render an in-period row at the asked granularity (an FY26 ask shows Q4FY26 as FY26)."""
    if not want:
        return
    from ..gate import _label
    for row in rows:
        if not isinstance(row, dict):
            continue
        got = _label("", str(row.get("period") or ""))[1]
        if got and got != want and label_within(got, want):
            row["period"] = want


def in_period(rows: Sequence[Any], slots: dict[str, Any],
              named: dict[str, Any] | None = None,
              hop: str | None = None) -> list[Any]:
    """Rows the gate's period check accepts, judged by the router's resolved window.

    The router resolves the asked period once into ``date_from/date_to/
    period_basis``; this keeps a planner from returning rows about another
    quarter/month/date.  ``None`` (no period asked, or an open lookback) keeps
    every row; a miss here is an honest empty hop, never a wrong-period row.
    """
    from ..gate import period_match
    out = []
    for row in rows:
        if period_match({"hop": hop, "rows": [row]}, slots, named) is False:
            continue
        out.append(row)
    return out


def load_planners() -> dict[str, Callable[..., dict[str, Any]]]:
    from . import compare, event, evidence, expectations, facts, resolve, ripple, screen, series
    return {
        "resolve": resolve.plan, "FACTS": facts.plan, "SERIES": series.plan,
        "SCREEN": screen.plan, "EVENT": event.plan, "EVIDENCE": evidence.plan,
        "COMPARE": compare.plan, "RIPPLE": ripple.plan,
        "EXPECTATIONS": expectations.plan,
    }
