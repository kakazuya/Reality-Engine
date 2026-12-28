# Dated answers and retired ISINs, 26 December 2026

Branch `astra-pit-cut-20261226` starts at main `a8eb927c5300ef4af0ec4a04eeff8950f31be9d3`.
It takes the publication and exchange-history changes from `astra-pit-isin-20261226` through
`026b37035`. The share-count experiments on that branch are excluded.

## What to use

Pass `as_of="YYYY-MM-DD"` to resolve a ticker, BSE code, company name or ISIN.
`dated_identity.py` first checks exchange history. If the ticker has no matching span,
security_master and bse_master can nominate an exact BSE ticker or company name, with
common company suffixes optional. Only a unique dated owner can answer. A BSE ticker
uses the numeric exchange code, and a retired master key needs proven filing continuity.
Partial and conflicting ticker spans refuse. Use undated discovery for fuzzy searches.

Explicit price ranges must have one proven owner throughout. For the default YTD
`price_extreme`, sparse trading may leave gaps. The snapshot-end owner can supply
its actual bars only when no intervening ticker or BSE code change conflicts.
Only a calendar-proven closed day can extend the latest NSE session.

Pilot filings are archived by symbol. An exact store ticker can still read its dated
filings on a non-trading day or before history starts. The fallback in `lookups_pilot3.py`
checks the pilot company rows, security master and available dated ticker and BSE owners.
It excludes synthetic identifiers, conflicting issuers and ambiguous codes. It does not
establish a trade or resolve a free-text alias. A proven re-key can select the same
issuer's filing archive. Missing exchange coverage alone does not discard a published filing.

For ownership percentages, select the last quarter and revision already broadcast by the
end of the local day. Check ownership at the quarter, including when the filing has a stale
ISIN. The filing archive can be indexed under a successor identifier. Expansion requires a
common ticker, matching issuer and ordinary-equity class, and disjoint tenures. Keep a single
trading ISIN for market rows. Do not union unrelated companies that once used the same ticker.

## Reading a share count

`holding` returns `total_shares` and `best_share_count` together. Read the filing date in
`best_share_count_source.known_at` and the caveat in `notes`. A later share issue may not
be reflected. A missing total can coexist with published candidates or percentages.
Never infer a total from those alternatives.

* The main lookup retains its original key set, label tests, quarantine, period checks,
  400 annual-report rows, four results filings, standalone preference, paid-up/face division,
  20% plausibility test and rounding warning. A dated identity may veto the original keys.
  Publication comes from annual-report `filed_at` or results dissemination then broadcast.
  The original selection is a veto only. Run the identical selection on visible candidates
  and return the winner only if it is also the original winner. This prevents a late reference
  from selecting a different published annual report. No backfill, action adjustment, new
  agreement requirement or widening of the candidate limits.
* The FACTS planner retains its original eight-row window and first paid-up and face inputs.
  Both selected inputs must have public timestamps. The calculation and file order are unchanged.
* Pilot share capital retains its recorded `known_at` cutoff, period, basis and tie order.
  Read `share_capital.known_at` and `share_capital.warning`, also exposed in the fact answer.
  Some pilot source labels describe several possible timestamp sources. The date is what the
  store recorded. This change cannot establish which source supplied such a date or correct
  an inaccurate recorded date. The same stored cutoff applies to pilot quarterly results,
  ownership, formula inputs and dated SQL. Provenance includes `known_at_source` when present.
  A mixed ingestion label alone does not invalidate an otherwise eligible date.

These are historical filing amounts. The comparison establishes parity with main, not the
accuracy of its counts. In particular, PREMIERPOL on 2025-07-03 still carries the disputed
main figure from 2024-08-23. Independently check a filing before treating its count as current.

## Implementation map

| Area | Files and responsibility |
|---|---|
| Shared checks | `reality_engine/db/dated_identity.py` proves the owner and archive keys. `publication.py` supplies the SQLite publication predicates and per-quarter revision ranking. |
| Data tools | `plugins/reality-data/server/core.py`, `server.py` and `lookups_market.py` handle resolution, facts, delivery, prices and holdings. `lookups_docs.py` and `search_docs.py` check publication for pages, passages, nearest results and indexed hits. |
| Pilot | `lookups_pilot3.py`, `lookups_semantic.py`, `lookups_ratings.py` and `lookups_tech.py` apply dated ownership and availability to pilot rows, revisions, computed inputs and summaries. Dated SQL blocks direct reads of protected physical tables and page FTS. Use pilot search for text. |
| Query | In `reality_engine/query`, `answer.py`, `router.py` and `metrics.py` keep identifiers distinct and apply availability. In `planners`, `__init__.py`, `resolve.py`, `compare.py`, `facts.py`, `screen.py` and `series.py` select dated entities and inputs. `event.py`, `evidence.py` and `ripple.py` exclude unproven evidence. |
| V4 | `build_membership.py`, `fact_view.sql`, `fact_view_extras.sql` and `fact_view_holdings_isin.sql` constrain new materialisations. `execute.py`, `formulas.py`, `passages.py` and `run.py` check dated reads. Existing stores cannot recover a revision already overwritten. No rebuild was run. |

See [paired comparisons and test limits](../tasks/pit_isin_20261226/REPORT.md).
