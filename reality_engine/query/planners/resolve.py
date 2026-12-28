"""RESOLVE: canonical identity at ``as_of`` (never today's symbol)."""
from __future__ import annotations

from typing import Any

from . import envelope, identity_at

CHECKED = ["equity_intelligence.master_companies",
           "equity_intelligence.security_master",
           "equity_intelligence.symbol_isin_history"]


def _master(ctx: Any, key: str) -> dict[str, Any] | None:
    return ctx.one(
        "equity_intelligence",
        "SELECT isin, nse_symbol, bse_code, company_name, industry, sector, market_cap_tier, "
        "is_active, is_nifty500 FROM master_companies "
        "WHERE isin=?", (key,))


def _security(ctx: Any, key: str) -> dict[str, Any] | None:
    return ctx.one(
        "equity_intelligence",
        "SELECT isin, nse_symbol, bse_code, name, bse_status, first_trade, last_trade "
        "FROM security_master WHERE isin=?", (key,))


def plan(slots: dict[str, Any], as_of: str, ctx: Any) -> dict[str, Any]:
    keys = [k for k in [slots.get("symbol"), slots.get("isin"),
                        *(slots.get("symbols") or [])] if k]
    keys = list(dict.fromkeys(str(k) for k in keys))
    if not keys:
        return envelope("resolve", ok=False, na=True, checked=CHECKED,
                        detail="no entity named in the case",
                        nid_reason="gate G1: the question names no company, symbol or ISIN")
    target = slots if slots.get("symbol") or slots.get("isin") else {"symbol": keys[0]}
    history = identity_at(target, ctx, as_of)
    if not history:
        reason = f"gate G1: no unique symbol_isin_history mapping for {keys[0]} on {as_of}"
        return envelope("resolve", ok=False, why="no_doc", checked=CHECKED,
                        detail=reason, nid_reason=reason)
    isin = history[0]["isin"]
    symbol = next((r["symbol"] for r in history if r["exchange"] == "NSE"), None)
    code = next((r["symbol"] for r in history if r["exchange"] == "BSE"), None)
    try:
        master = _master(ctx, isin)
    except Exception:
        master = None
    try:
        security = _security(ctx, isin)
    except Exception:
        security = None
    row = {
        "isin": isin, "symbol": symbol, "bse_code": code,
        "company": (master or {}).get("company_name") or (security or {}).get("name"),
        "industry": (master or {}).get("industry"), "sector": (master or {}).get("sector"),
        "market_cap_tier": (master or {}).get("market_cap_tier"),
        "is_active": (master or {}).get("is_active"),
        "as_of": as_of, "known_at": as_of, "ref": f"symbol_isin_history:{_window(history)}",
    }
    return envelope(
        "resolve", ok=True, rows=[row], provenance=[{"ref": row["ref"], "known_at": as_of}],
        pit=f"identity at {as_of}: symbol windows containing the date",
        checked=CHECKED,
        detail=f"{symbol or isin} = {row['company']} ({isin}), "
               f"{(row['industry'] or 'industry n/a')}, tier {row['market_cap_tier'] or 'n/a'}")


def _window(history: list[dict[str, Any]]) -> str:
    if not history:
        return "none-at-as_of"
    first = history[0]
    return f"{first.get('symbol')}@{first.get('first_date')}..{first.get('last_date') or 'open'}"
