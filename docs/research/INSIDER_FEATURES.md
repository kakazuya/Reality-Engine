# Insider and promoter trade features, point in time (T-276, W3)

Code: `reality_engine/research/insider_features.py`. Tests:
`reality_engine/tests/test_insider_features.py` (9 passed).

```bash
PYTHONPATH=. python -m reality_engine.research.insider_features \
  --snapshot <truth_*.duckdb> [--panel D:/RealityEngine/t260_v5/forward_panel.parquet] \
  [--out-dir D:/RealityEngine/w3/features]
```

One output parquet per snapshot, written once (refuses overwrite without
`--overwrite`), sorted by (`entity_id`, `date`), plus a coverage JSON beside
it. First run: `D:/RealityEngine/w3/features/insider_features_truth_2026-12-08.parquet`
(99,284 rows, 2,307 companies, signal dates 2019-01-31 to 2026-11-30 — the
panel's rebalance dates) and
`insider_features_truth_2026-12-08_coverage.json`. The snapshot is opened
read-only; no live store is touched. Tables are read by name
(`nse_insider`, `nse_pit_filings`, `nse_pit_xbrl_facts`, `bse_insider`,
`isin_entity`, `symbol_isin_history`, `px_daily`), so the same code re-runs
on the W1-rebuilt snapshot.

## Events

One deduplicated event table from three sources:

| Source | Rows loaded | known_at min | known_at max | Companies |
|---|---|---|---|---|
| `nse_insider` | 322,692 | 2015-11-19 | 2026-05-02 11:16 UTC | 2,306 |
| `nse_pit_xbrl` (XBRL) | 8,878 | 2026-05-02 | 2026-12-04 14:05 UTC | 770 |
| `bse_insider` | 178,518 | 2017-02-28 (shard) | 2022-06-30 (shard) | 2,283 |

After dedupe: 368,013 events.

- **known_at** is the earliest source-published time (`known_at_utc`, already
  resolved from `disseminated_at`/`broadcast_at` in the snapshot), never the
  trade date. An event counts from the first trading session on/after
  `known_at` (sessions from `px_daily`).
- **XBRL** (`nse_pit_*`): one event per `Disclosure<N>` context — acquirer
  (`NameOfThePerson`), category (`CategoryOfPerson`), transaction type and
  mode, quantity, value, prior holding, from/to dates; company ISIN from the
  `MainI` context. `prev_app_id` chains collapse to the latest revision
  only; its events carry the revision's `known_at_utc` (revised values were
  not public earlier). Derivative-only contexts are skipped.
- **BSE** (`bse_insider.raw_json`): the snapshot rows carry **no published
  time at all** (`known_at_utc` is NULL on all 179,679 rows) and the JSON
  holds only the credit/debit trade date. `known_at` therefore falls back
  to the monthly shard end date, flagged
  `known_at_quality='shard_fallback'`. BSE rows duplicating an
  `nse_insider` disclosure merge onto the real published time in dedupe, so
  the fallback only ever applies to BSE-only rows, and always late, never
  early.
- **Dedupe**: same trade in several sources merges on (entity, person,
  qty, acq_from, txn_class), keeping the earliest published time.
- **Company resolution**: by ISIN, never symbol alone. `nse_insider` has no
  ISIN column, so symbol+known-date windows (`nse_symbol_isin` union
  `symbol_isin_history`) map to the ISIN the symbol denoted that day, then
  `isin_entity` to the entity — an ISIN change lands on the one company.
  XBRL and BSE carry the ISIN directly. 15,416 `nse_insider` rows (338,108
  in table) resolve to no entity and are dropped, counted here.

## Classification and features

Person groups: promoter, promoter_group, director, kmp, designated_person
(includes Employees/Designated Employees), other. Trade classes:
market buy/sell (the only signal classes), ESOP, pledge
create/revoke/invoke, off-market, inter-se, gift, other — the non-market
classes get their own columns, never the net-signal columns.

Monthly features at every panel (entity, date), windows on the effective
date, strictly `effective <= date`:

- `insider_net_to_mcap` (= `insider_net_3m_to_mcap`), `insider_net_{1,3,6}m_to_mcap`
  — all-insider open-market net buy value / market cap at the date.
- `promoter_net_{1,3,6}m_to_mcap` — promoter group only.
- `nonprom_dir_kmp_net_{1,3,6}m_to_mcap` — non-promoter directors/KMP only.
- `n_buyers_3m`, `n_buyers_6m` — distinct open-market buyers.
- `buy_to_prior_holding_3m` — sum over buys of qty / prior holding shares.
- `cluster_buy_flag` — ≥3 distinct buyers in the trailing 30 days.
- `promoter_net_selling_6m_to_mcap`, `promoter_sell_veto_6m` (net promoter
  selling over 6 months below zero).
- `days_since_last_buy`, `n_market_events_6m`, `has_insider_event_6m`.
- Separate: `esop_buy_6m_to_mcap`, `pledge_create_6m_to_mcap`,
  `nonmarket_net_6m_to_mcap` (off-market/gift/inter-se signed).

Net features are 0.0 when no qualifying event falls in the window;
`has_insider_event_6m`/`n_market_events_6m` separate "no trades" from "no
coverage". Ratios are NaN where panel market cap is missing. **Extremes are
kept, not clipped**: `insider_net_3m_to_mcap` ranges to −2618 (tiny or
wrong market caps in the panel) — clip or guard before any book use.

## Coverage and continuity

Events and companies with ≥1 event, by year (after dedupe):

| Year | Events | Companies | Share of month-ends with any event in prior 6m |
|---|---|---|---|
| 2021 | 40,057 | 1,484 | 0.581 |
| 2022 | 23,171 | 1,321 | 0.520 |
| 2023 | 17,220 | 859 | 0.348 |
| 2024 | 15,665 | 914 | 0.320 |
| 2025 | 12,804 | 987 | 0.297 |
| 2026 | 11,645 | 1,000 | 0.282 |

**Continuous through 2026-12-04: yes, for published sources.**
`nse_insider` runs to 2026-05-02 11:16 UTC and the NSE PIT XBRL feed starts
the same day, running to 2026-12-04 14:05 UTC — the handover the old panel
missed. Two caveats: (1) the BSE table ends with the 2022-06 shard and has
no publish times (above); (2) raw `nse_insider` ingest in the snapshot
itself thins from 2023 (18,822 rows in raw 2023 vs 58,542 in 2018) — that
decline is in the source table, not introduced here, and the W1 rebuild
should explain it.

## Old panel column vs new

Old `insider_net_to_mcap` (`t260_v5`, reads only `nse_insider`, any
mode Buy/Sell incl. ESOP, 91-day window) vs new 3-month market-only net:

| Year | Rows | Old non-blank | Spearman corr | Old blank, new non-zero | Old blank, any new event (6m) |
|---|---|---|---|---|---|
| 2021 | 11,421 | 3,818 | 0.680 | 593 | 2,819 |
| 2022 | 12,039 | 3,064 | 0.710 | 653 | 3,198 |
| 2023 | 13,513 | 2,921 | 0.788 | 26 | 1,784 |
| 2024 | 17,038 | 3,306 | 0.793 | 24 | 2,147 |
| 2025 | 16,124 | 2,722 | 0.764 | 31 | 2,060 |
| 2026 | 15,506 | 1,160 | 0.782 | 1,092 | 3,219 |

Correlation is high where both exist; the differences are the ESOP/mode
exclusion, dedupe, and ISIN resolution. In 2026 the old column dies
(non-blank falls to 1,160) while the new one keeps 1,092 non-zero values
the old left blank — the XBRL handover working as intended.

## Signal check (signal discovery, not a book result)

Mean per-month Spearman rank correlation with next 6/12-month excess return
(panel `ret_ex_6m`/`ret_ex_12m` as target only), 36 months in 2021–2023,
24/21 months in 2024–2025:

| Feature | 2021–23 →6m | 2021–23 →12m | 2024–25 →6m | 2024–25 →12m |
|---|---|---|---|---|
| insider_net_6m_to_mcap | +0.057 | +0.070 | +0.004 | +0.009 |
| insider_net_3m_to_mcap | +0.051 | +0.064 | +0.012 | +0.015 |
| promoter_net_6m_to_mcap | +0.036 | +0.040 | −0.005 | +0.002 |
| nonprom_dir_kmp_net_6m_to_mcap | +0.021 | +0.036 | +0.012 | +0.008 |
| n_buyers_6m | +0.021 | +0.016 | +0.016 | +0.019 |
| buy_to_prior_holding_3m | +0.024 | +0.019 | +0.018 | +0.026 |
| days_since_last_buy | −0.025 | −0.027 | −0.036 | −0.047 |
| esop_buy_6m_to_mcap | −0.046 | −0.067 | +0.004 | +0.009 |
| pledge_create_6m_to_mcap | −0.018 | −0.032 | +0.021 | +0.033 |

Honest read: insider net buying carried a real but modest rank signal in
2021–2023 and faded to near zero in 2024–2025; recency of the last buy
(`days_since_last_buy`, negative) is the most stable of the set. This is
signal discovery on `truth_2026-12-08`, not a book result, and per the
objective it must be re-run on the rebuilt snapshot before acceptance.

## Not verified

- The `.scratch/.../wf05_insider_coverage.py` script named in the brief is
  not present in this worktree; the brief's stated finding (old column reads
  only `nse_insider`, ending 2 May 2026) was re-verified directly against
  the snapshot tables above.
- BSE shard-end `known_at` is an upper-bound fallback, not a publish time.
- Extreme ratios from panel market caps (see above) are flagged, unclipped.
