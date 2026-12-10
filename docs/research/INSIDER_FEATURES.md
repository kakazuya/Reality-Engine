# Insider and promoter trade features, point in time (T-276, W3)

Code: `reality_engine/research/insider_features.py`. Tests:
`reality_engine/tests/test_insider_features.py` (14 passed).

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
  trade date. An event counts at signal date D only if its `known_at` is at
  or before 15:30 IST on D (the session close): published at/before 15:30
  IST it counts from the first trading session on/after that IST day;
  published after 15:30 IST it counts from the next trading session
  (sessions from `px_daily`). An event at 16:00 IST on a month-end is
  therefore excluded at that month-end and included at the next. (Round-1
  fix: the old IST-date normalisation counted same-day after-close
  publications; the checker found 20,082 market events published after
  15:30 IST on a panel date.)
- **XBRL** (`nse_pit_*`): one event per `Disclosure<N>` context — acquirer
  (`NameOfThePerson`), category (`CategoryOfPerson`), transaction type and
  mode, quantity, value, prior holding, from/to dates; company ISIN from the
  `MainI` context. `prev_app_id` chains collapse to the latest revision
  only; its events carry the revision's `known_at_utc` (revised values were
  not public earlier). **In this snapshot that logic never fires**: all 14
  distinct `prev_app_id` values (15 rows) point outside `nse_pit_filings`
  and 0 rows have their previous filing present, so no revision chain with
  both ends exists here — latest-revision handling is covered only by the
  unit test (`test_revision_chain_counts_once`). Derivative-only contexts
  are skipped.
- **BSE** (`bse_insider.raw_json`): the snapshot rows carry **no published
  time at all** (`known_at_utc` is NULL on all 179,679 rows) and the JSON
  holds only the credit/debit trade date. BSE-only rows therefore still
  carry the shard fallback time, flagged
  `known_at_quality='shard_fallback'`: 23:59 IST on the last date in the
  shard file's `YYYY-MM-DD_YYYY-MM-DD.csv` range. What the evidence shows:
  every one of the 65 shard files in this snapshot is a calendar month
  (2017-02-01_2017-02-28 through 2022-06-01_2022-06-30), so the fallback
  date is a month-end — but it is **not** a guaranteed upper bound on the
  true publication time, and the earlier "always late, never early" claim
  was wrong. 523 deduped events (117 market trades) duplicated a published
  NSE/XBRL disclosure but, under the old earliest-time ordering, kept the
  BSE row because its shard time was earlier than the true publication —
  i.e. the fallback precedes the truth for those rows (767 BSE duplicate
  rows in total have a shard time before the earliest published time in
  their dedupe group). Dedupe now always prefers the real published row
  over a shard-fallback row, so those 523 duplicates use the true
  publication time (kept BSE events fall 48,942 → 48,419 and
  `nse_insider` rises by the same 523; total events unchanged at
  368,013); for BSE-only rows the
  shard time cannot be verified against any publication time in the
  snapshot and remains a residual point-in-time risk. Checked 10 Dec on
  truth_2026-12-10: with the trade date parsed correctly, every BSE trade
  date lies inside its shard month (0 after the shard end), so at the
  monthly signal date the shard month-end is never earlier than W1's
  depository-date + 5 business days bound (`silo_holdings.py`).
- **BSE trade-date formats** (`parse_bse_acq_date`, 10 Dec): the
  credit/debit date is `M/D/YYYY h:mm:ss AM` on 152,947 rows and
  `DD-MM-YYYY HH:MM:SS` (day first) on 26,732 (2018-19 shards, 2021-04,
  2021-07, 2022-06). The earlier bare dateutil parse read the dashed form
  month first and swapped 9,284 rows, which kept 128 BSE duplicates of
  NSE trades apart in the dedupe key (events 368,013 -> 367,885 after the
  fix; on truth_2026-12-10, 221 rows change in at least one feature column,
  mainly `pledge_create_6m_to_mcap` (99 rows), `insider_net_6m_to_mcap`
  (88) and `n_market_events_6m` (58); `buy_to_prior_holding_3m` changes
  only by float rounding (28 rows, at most 2.8e-14), so v1's monthly top
  20 is identical in all 60 months of 2021-2025). Check:
  `D:/RealityEngine/w3/checks/insider_bse_date_check_1.md` (PASS). Each format is now parsed
  explicitly (test `test_bse_acq_date_formats_day_first_dash_and_us_slash`).
- **Dedupe**: same trade in several sources merges on (entity, person,
  qty, acq_from, txn_class). Rows with a real published time rank before
  shard-fallback rows, then earliest published time wins — so among
  published duplicates the earliest published time is kept, which is
  point-in-time safe. **Open risk for W1**: this key can also collapse
  distinct same-filing tranches, because it carries neither the source
  context nor the value. Example: app 1730 (LAMOSAIC, 2026-07-07) has 24
  `Disclosure` contexts of 30,000 sold each by the same person with the
  same `acq_from` (values stepping 1,230,000 / 1,233,000 / 1,236,000 and
  prior holdings stepping down by 30,000 per context — sequential
  tranches, not duplicates) and they collapse to 1 event. In total 6,521
  dedupe key groups contain rows with differing `value_inr` (counting a
  missing value as distinct). Resolving
  tranche identity (source context / prior holding) is left to W1; this
  round does not change the key, so the event count is unchanged.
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
- Every `*_to_mcap` ratio above also has a `<feature>_clip` companion
  winsorised to [-1, 1] (raw columns kept unchanged).

Net features are 0.0 when no qualifying event falls in the window and the
market cap is known; `has_insider_event_6m`/`n_market_events_6m` separate
"no trades" from "no coverage". **Every market-cap ratio is NaN (never
0.0) where panel market cap is missing or invalid** — including
entity-months with no events at all (2,891 such entity-months were 0.0 in
round 1); counts and flags stay 0/False there. **Extremes are kept in the
raw columns, with winsorised companions**: each ratio also has a
`<feature>_clip` column clipped to [-1, 1]. The worst raw row is not a
tiny-market-cap artefact: INE284S reaches −2618 on
`insider_net_3m_to_mcap` (2023-10-31) because one source sell value is
Rs 5.499e13 (`nse_insider` SJS / Evergraph Holdings, 5.498689e13,
acq_from 2023-08-22) divided by a normal market cap of about Rs 2.13e10.
The same warning is written into the coverage JSON (`warnings`) and the
parquet metadata: books must use the `_clip` columns or their own guard.

## Coverage and continuity

Events and companies with ≥1 event, by year (after dedupe):

| Year | Events | Companies | Share of month-ends with any event in prior 6m |
|---|---|---|---|
| 2021 | 40,059 | 1,484 | 0.577 |
| 2022 | 23,180 | 1,321 | 0.525 |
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
| 2021 | 11,421 | 3,818 | 0.690 | 588 | 2,774 |
| 2022 | 12,039 | 3,064 | 0.704 | 671 | 3,257 |
| 2023 | 13,513 | 2,921 | 0.792 | 27 | 1,788 |
| 2024 | 17,038 | 3,306 | 0.792 | 22 | 2,143 |
| 2025 | 16,124 | 2,722 | 0.768 | 23 | 2,054 |
| 2026 | 15,506 | 1,160 | 0.790 | 1,079 | 3,219 |

Correlation is high where both exist; the differences are the ESOP/mode
exclusion, dedupe, and ISIN resolution. In 2026 the old column dies
(non-blank falls to 1,160) while the new one keeps 1,079 non-zero values
the old left blank — the XBRL handover working as intended.

## Signal check (signal discovery, not a book result)

Mean per-month Spearman rank correlation with next 6/12-month excess return
(panel `ret_ex_6m`/`ret_ex_12m` as target only), 36 months in 2021–2023,
24/21 months in 2024–2025. Base features only — the `_clip` companions are
winsorised copies and are not scored separately:

| Feature | 2021–23 →6m | 2021–23 →12m | 2024–25 →6m | 2024–25 →12m |
|---|---|---|---|---|
| insider_net_6m_to_mcap | +0.061 | +0.073 | +0.008 | +0.013 |
| insider_net_3m_to_mcap | +0.052 | +0.065 | +0.017 | +0.020 |
| promoter_net_6m_to_mcap | +0.038 | +0.041 | −0.005 | +0.002 |
| nonprom_dir_kmp_net_6m_to_mcap | +0.023 | +0.037 | +0.015 | +0.011 |
| n_buyers_6m | +0.021 | +0.015 | +0.015 | +0.019 |
| buy_to_prior_holding_3m | +0.022 | +0.018 | +0.018 | +0.026 |
| days_since_last_buy | −0.023 | −0.025 | −0.036 | −0.047 |
| esop_buy_6m_to_mcap | −0.049 | −0.072 | −0.000 | +0.003 |
| pledge_create_6m_to_mcap | −0.021 | −0.036 | +0.019 | +0.030 |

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
- BSE-only rows carry the shard-month-end fallback `known_at` (no BSE
  publish times exist in the snapshot). It is not a verified upper bound:
  523 deduped events kept a BSE shard row over a published duplicate
  because the shard time was earlier than the true publication (those now
  dedupe onto the published time); BSE-only rows cannot be checked and
  remain a residual point-in-time risk.
- No `prev_app_id` chain with both ends present exists in this snapshot
  (14 distinct values, all outside `nse_pit_filings`), so latest-revision
  logic is unit-test-only here.
- The dedupe key may collapse distinct same-filing tranches (app 1730:
  24 contexts × 30,000 sold → 1 event; 6,521 key groups with differing
  `value_inr`) — open risk for W1, listed above with counts.
- Extreme raw ratios (see above) are flagged in the coverage JSON and
  parquet metadata; raw columns are kept and `<feature>_clip` companions
  are provided — books must use the `_clip` columns or their own guard.
