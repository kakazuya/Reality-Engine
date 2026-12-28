"""Point-in-time predicates for exchange records stored in local (IST) ISO format."""

from .dated_identity import nse_owner

# A filing submission alone does not prove it was public. Prefer dissemination
# when both stamps exist. Never fall through a later dissemination to submission.
RESULT_STAMP = "COALESCE(NULLIF(f.dissem_ts,''), f.broadcast_ts)"


def published_by(column: str, *, timestamp: bool = True) -> str:
    """SQLite predicate with a single day parameter. Only internal column expressions.

    Raw exchange filings require a clock. An explicit publication day in a
    day-resolution store can be used at end of day without inventing a clock.
    Check shape and calendar before comparing so empty strings cannot win.
    """
    day = f"substr({column},1,10)"
    shape = (f"({column} GLOB '????-??-??[T ]??:??:??*' AND "
             f"substr({column},12,2) < '24' AND time({column}) IS NOT NULL)")
    if not timestamp:
        shape = f"(length({column})=10 OR {shape})"
    return f"{day} <= ? AND date({day}, '+0 days') = {day} AND {shape}"


# Historical panels expose publication days or local timestamps.
KNOWN_BY = published_by("known_at", timestamp=False)


def ownership_rows(where: str) -> str:
    """Elect by quarter before ranking. Limit history probes to candidate tickers."""
    # Filter the exchange rows to candidate symbols first. Always test ambiguity
    # against the entire history, including competing owners outside the request.
    return (
        "(WITH targets AS (SELECT DISTINCT symbol, isin FROM symbol_isin_history "
        f"WHERE exchange='NSE' AND {where}) "
        "SELECT t.isin, s.symbol, s.quarter_end, s.promoter_pct, s.public_pct, s.broadcast_at, "
        "row_number() OVER (PARTITION BY t.isin, s.quarter_end ORDER BY s.broadcast_at DESC) "
        "AS revision_rank FROM targets t JOIN shp_index s ON s.symbol=t.symbol "
        f"WHERE t.isin={nse_owner('s.symbol', 's.quarter_end')} "
        f"AND s.quarter_end <= ? AND {published_by('s.broadcast_at')})"
    )
