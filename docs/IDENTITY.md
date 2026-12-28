# Identity and "what was known on that day" (T-258 family)

Round 4 (23 Dec 2026) on branch `identity` from `e84a3355` (not merged, not pushed). One new side
database:

```
D:/RealityEngine/research/identity/identity.duckdb   238.0 MB (< 300 MB limit)
```

Live stores were read only (`truth_2026-12-05.duckdb` read_only, `equity_intelligence.db` through
`connect_ro`); no live writes, no `.db` copies, no VACUUM. Build goes to `.building.duckdb` and
renames after checks pass. Build ~35-51 s; tests ~42 s (the diff test rebuilds `f4a7a1a8` in ~42 s).

```
python -m reality_engine.scripts.identity_build
python -m pytest reality_engine/tests/test_identity.py -q
python -m reality_engine.scripts.identity_build --extra-companies 5 --out <tmp.duckdb>
```

Code: `reality_engine/scripts/identity_build.py`, `reality_engine/identity_checks.py`,
`reality_engine/tests/test_identity.py`. Frozen samples and hashes:
`reality_engine/tests/fixtures/identity/` (`samples_meta.json`, `round2_meta.json`,
`id_stability_proof.json`).

## What `change_date` means

`isin_change.change_date` and `isin_change_audit.change_date` are **not the legal date**. The column `date_meaning` in both tables says so.
- Corporate action (464 rows): the ex-date, when the price adjusts. NSE's own file usually shows the new ISIN one session later (232 measured: 172 one calendar day later, the others mostly 2 to 4 over a weekend or holiday). To join prices by ISIN use `security_isin_observed`, not this date.
- Price step at the open or observed switch: the first day the new ISIN trades.
- `security_name` ISIN `valid_from` / `valid_to` follow the same date (`valid_to = change_date - 1 day`).

## Round 4 repairs

### 1. Price steps are overnight open adjustments, not close-to-close ratios

- A price step now requires the day's **open** against the previous close **on that exchange**
  (raw `px_nse`/`px_bse`, previous close taken as the prior trading row on that exchange, unadjusted
  price series), beyond one tick (0.01), matching a plausible face-value split/consolidation ratio
  (near `0.05, 0.10, 0.125, 0.2, 0.25, 1/3, 0.4, 0.5, 0.6, 2/3, 0.75, 0.8, 1.25, 1.5, 2, 2.5, 3,
  4, 5, 10, 20, 25, 30, 50, 100` within 15%, with a split/consolidation-scale move <=0.75 or >=1.25),
  or confirmed by a face-value action whose ex-date has an open adjustment. Close-to-close ratios
  are no longer evidence anywhere. One-tick moves (e.g. 0.10 -> 0.10 or 0.10 -> 0.11) are ignored.
- **YESBANK** `INE528G01027 -> INE528G01035` is **2020-03-16** (`evidence='observed_switch'`): the
  first NSE session the new ISIN trades, immediately after the old ISIN's last session (gap 1
  session), with both exchanges trading the new ISIN and repricing at the open (NSE open 26.70 vs
  prev close 25.55, BSE open 23.15 vs 25.55). It was 2020-03-17 from the close rally ratio 1.58.
- **BIRLACOT** `INE655I01024 -> INE655I01032` is **NULL** (`no_common_exchange_switch_and_no_step`):
  no common exchange switch, NSE opens at the prior close 0.10 (repeated one-tick 0.10/0.05 move) and
  BSE closed 0.07 both days.
- Other old price steps whose open did not meet the rule became NULL (29 dated rows in total,
  including BIRLACOT); evidence and old/new values are listed in
  `D:/RealityEngine/controller/command/reviews/identity_round4_changes.csv`.

### 2. Direction and the current master ISIN

- Chain direction now enforces: the action naming an old ISIN precedes the master current ISIN, and
  **the last ISIN of every chain is the current master ISIN** (`security.isin_current`, selected from
  observed last dates and master lists). Exchange edges, action-old ISIN edges and master-last edges
  are topologically ordered; tied/back-filled histories cannot put another ISIN after the current
  one.
- **JBCHEPHARM** is now `INE572A01028 -> INE572A01036` dated **2023-09-18** (corporate_action, Rs 2
  to Rs 1 split on 01028; both opens halve: NSE 1478/2956.95, BSE 1484/2955.8). The reverse pair
  `01036 -> 01028` is gone; 01028 valid_to 2023-09-17, 01036 valid_from 2023-09-18.
- Every one of the 7,939 securities has chain terminal = `security.isin_current`; every transition
  chain's terminal is in the exchange master ISIN lists (692 transition chains checked, 0
  mismatches).

### 3. The six strictly recoverable empty dates filled

All exchange boundaries are retained for a transition (earlier code minimised to one reference and
discarded the later exchange). On a direct boundary date where both exchanges trade and both show an
overnight open adjustment, both must match a plausible split/consolidation ratio and agree within
10% (`strict_both_exchange=True`). This filled exactly the six strict empty transitions:

| Security | Old -> new ISIN | change_date | Open ratios NSE / BSE |
|---|---|---|---|
| INE149A | INE149A01025 -> INE149A01033 | 2017-09-25 | 0.725 / 0.684 |
| INE220J | INE220J01017 -> INE220J01025 | 2013-07-04 | 0.676 / 0.697 |
| INE237A | INE237A01028 -> INE237A01036 | 2026-01-14 | 0.200 / 0.199 |
| INE268L | INE268L01020 -> INE268L01046 | 2024-09-10 | 9.799 / 9.801 |
| INE309M | INE309M01012 -> INE309M01020 | 2024-11-05 | 0.209 / 0.209 |
| INE483S | INE483S01020 -> INE483S01038 | 2026-10-19 | 9.808 / 9.124 |

Nothing was inferred from an isolated resumption: one-exchange/flat or disagreeing cases (e.g.
INE087J, INE672K, INE105A, INE817H, INE458B) and `INE914G` POLYSPIN remain NULL with reasons.
Batch NSE metadata switch dates (2021-10-27, 2021-11-04 and other dates with >=5 simultaneous NSE
ISIN changes) are not used as observed-switch dates.

### 4. Current ISIN-change counts (`isin_change`, 745 transitions)

**682 dated / 63 NULL**: **464 `corporate_action`**, **217 `price_step`**, **1 `observed_switch`**
(YESBANK), and 63 NULL: 56 `no_action_or_step_near_switch`, 6
`no_common_exchange_switch_and_no_step`, 1 `multiple_late_price_steps`. Whole-table audit
(`isin_change_audit`, all 745 rows, plus `date_meaning`): **0 flagged** of 682 dated rows;
`gap_report` has `isin_changes_audit_total=682`, `isin_changes_audit_flagged=0`.

### 5. Changes against `e84a3355` (whole table, in `identity_round4_changes.csv`)

37 transitions changed date or direction: 1 direction reversed (JBCHEPHARM, same event day 2023-09-18),
1 date changed (YESBANK 2020-03-17 -> 2020-03-16 with observed_switch), 6 empty dates filled (the
strict six above), 29 old `price_step` dates became NULL (BIRLACOT and 28 whose open did not meet the
overnight-plausible / dual-exchange test). Row counts and all non-ISIN tables are unchanged.

## Prior round-3 fixes retained

- **Ordering**: ISINs of one security ordered by last observed date across `px_nse`/`px_bse`, with
  action/master constraints; BSE back-filled starts cannot reverse NSE order. `INE927D` (JBMA)
  remains `01010->01028` 2014-10-08, `01028->01044` 2022-02-21, `01044->01051` 2025-01-31.
- **Actions**: only actions whose ISIN is one of the security's observed ISINs; matched one-to-one
  and monotonically by DP within +/-5 days of any exchange boundary or an open adjustment on the
  action ex-date (never by equal counts or `actions[-k:]`). `INE802C` SSWL 2021-11-18; `INE920A`
  DOLPHIN 2023-08-21 (price_step); `INE235C` SUMEETINDS 2025-06-19 / 2025-10-03; `INE0138`
  KSHITIJPOL 2022-10-27; `INE914G` NULL (`no_action_or_step_near_switch`). Early-switch single late
  plausible step remains for KSHITIJPOL/INE0HPK.
- **IN9 / DVR / partly-paid**: 179/179 IN9 ISINs covered: 4 DVR lines (5 ISINs TATAMTRDVR,
  JISLDVREQS, FELDVR, GUJNREDVR) as `equity_separate` linked to `SEC_INE155A`/`SEC_INE175A`/
  `SEC_INE623B`/`SEC_INE110D`; 174 partly-paid/other in `other_instrument` (313 rows total);
  `security` 7,939; `security_name` 73,351; `security_isin_observed` 10,856.
- **Small gaps**: `listed_not_trading` excluded from `ended` (ALL 1,386, total 1,442); symbolchange
  new-symbol `valid_to` closed (DPTL 2014-11-11, DPL 2019-01-01, DVL NULL); 17 pre-2010 chains
  resolved, old symbols attached 286, ABANLOYD attached.

## Comparison with `f4a7a1a8` (recomputed in tests, no stored diff file)

The test rebuilds `f4a7a1a8` from git into a temporary checkout, recomputes keys/tables live against
the current database, and checks: `security` old_only 0 / new_only 4 all `SEC_IN9*`;
`security_isin_observed` old_only 0 / new_only 9 all IN9; `security_name` old-only/new-only rows
outside IN9 only `attr='isin'` date repairs or `NSE symbolchange.csv` rows (no unrelated names,
symbols, codes); `results_key_usable` and `results_key_public` old_only 0 and new_only all IN9
(DVR result keys added from previously excluded rows); facts tables unchanged by round 4. The old
stored `round3_diff.json` was deleted.

| Table | Rows in current build | Note |
|---|---:|---|
| `security` | 7,939 | 7,933 ordinary + 6 `equity_separate` (2 GACM + 4 IN9 DVR) |
| `security_name` | 73,351 | dated `isin`, `nse_symbol`, `bse_code`, `name`; ISIN effective dates + observed ranges |
| `security_isin_observed` | 10,856 | observed ISIN ranges per exchange (cleaned wrong-ISIN rows, includes IN9 DVR) |
| `isin_change` | 745 | old->new transitions; `change_date` (NULL unsettled, meaning = first day new ISIN trades), `evidence`, `reason`, `detail`, `date_meaning` |
| `isin_change_audit` | 745 | whole-table audit: nearest new first day / price step, flag, reason, `date_meaning` |
| `source_fault` | 8 | repair list for wrong NSE rows in `px_nse` and `px_daily` (4 blocks each) |
| `doubtful` | 5 | 1 GACM overlapping-ISIN row + 4 wrong-ISIN block rows (rows stay with symbol's company) |
| `ended` | 1,442 | 1,386 ALL full ends + 56 moved_exchange; reasons liquidation 2, unknown 1,384 |
| `other_instrument` | 313 | 139 original partly-paid/other + 174 IN9 partly-paid/other |
| `placeholder_document_map` | 4 | INE_AUTO placeholder doc ISINs mapped by symbol |
| `source_files` | 2 | durable exchange lists + sha256 |
| `trading_days` | 4,187 | trading sessions 2010-2026 |
| `results_key_source` | 111,727 | snapshot results_key + security_id + basis + filing_date + usable_from |
| `results_key_usable` | 107,728 | one version per key+usable_from (`usable_from`/`usable_to`) |
| `results_key_public` | 107,829 | one version per key+filing_date (`public_from`/`public_to`) |
| `results_facts_source` | 15,027,309 | snapshot results_facts copy sorted by file |
| views / macros | — | `results_key_known`, `results_facts_known`, `results_facts_public`; `results_key_on`, `results_key_public_on`, `results_facts_on`, `results_facts_public_on` |
| `results_date_quality`, `inventory`, `gap_report`, `check_results`, `build_meta` | — | audit counts |

Excluded key rows: total 111,727 = 107,728 usable + 325 unknown date + 138 no security + 1,172 no
`period_end` + 810 no `period_start` + 0 no usable_from + 1,554 same-usable-day superseded. Public
view 107,829 (1,453 same-public-day superseded). Facts: 15,027,309 = 14,522,307 usable + 67,985
unknown date + 15,798 no security + 96,217 no period_end + 83,733 no period_start + 0 no
usable_from + 241,269 superseded usable day (224,440 public). 26,685 duplicate-value XBRL groups
inside filings kept as source.

## Gap (headline unchanged)

6,264 ordinary companies traded since 2019; 5,570 active today; **694 no longer trading** (389
delisted, 217 suspended, 63 listed-not-trading, 25 unknown). Of those 694: prices 694, results 223,
any document 150 (annual reports 149, presentations 1, concall 2), announcements 180; absent from
`master_companies` 542, from `security_master` 25. Alive Jan 2019 4,369 (3,824 traded in Jan
2019). Snapshot/live counts in `inventory`: `px_daily` 13,895,853; `px_bse` 13,410,397; `px_nse`
7,790,544; security_master 8,206 snapshot / 8,702 live; symbol_isin_history 8,582 / 9,963;
isin_rekey_log 7,789; master_companies 6,940.

## Checks (all stored in `check_results`)

| Check | Result |
|---|---|
| Old 60 company sample + earlier rounds | 60/60 right, 0 wrongly joined; restated seed 20270303 public key/facts 30/30, usable after 30/30, before 29/30; seed 20270304 changed ISIN 20/20, reused symbols/names 20/20 |
| Round-2 reviewer ISIN dates | TATASTEEL 2022-07-28, JUBLFOOD 2022-04-19, HDFCBANK 2011-07-14 / 2019-09-19 (4/4) |
| Round-3 named ISIN cases | JBMA 3 dates; POLYSPIN NULL; SSWL 2021-11-18; DOLPHIN 2023-08-21; SUMEETINDS 2025-06-19 & 2025-10-03; KSHITIJPOL 2022-10-27 |
| Round-4 date meaning | `date_meaning` present and constant on all 745 `isin_change` and audit rows |
| Round-4 directed intervals | 22/22 directed (old,new,day) rows incl. YESBANK 2020-03-16, JBCHEPHARM 01028->01036 2023-09-18 (0 reverse), BIRLACOT NULL, the six strict fills, prior named cases |
| Round-4 terminal/master | every one of 7,939 securities chain terminal = `security.isin_current`; 692 transition chains master-list checked, 0 mismatches; no branches/cycles |
| Round-4 open evidence | 217/217 dated `price_step` rows have raw unadjusted open vs previous exchange close beyond one tick and a plausible ratio |
| Round-4 recomputed diff | live rebuild of `f4a7a1a8`: existing security/observed/result keys unchanged; only ISIN date/symbolchange/IN9 changes; current round-4 content asserted |
| Whole-table ISIN audit | 745 rows; 682 dated; 63 NULL; **0 flagged**; audit table matches `isin_change` |
| IN9 lines | 4 DVR securities (5 ISINs) linked; 174 IN9 in `other_instrument`; 179/179 IN9 ISINs covered |
| Known-on-that-day invariants | 0 rows visible before filing date across 107,728 usable key / 107,829 public key / 14,522,307 usable facts / 14,539,136 public facts; usable_from rule 0 violations |
| Lasting ids | 5-extra-companies rebuild: all 7,939 existing ids identical (`id_stability_proof.json`) |
| File size / build | 238.0 MB; ~35-51 s; 20 tests pass |

## Tests (`reality_engine/tests/test_identity.py`)

New round-4 tests each fail on `e84a3355`: `test_r4_directed_intervals_date_meaning_and_empties`
(directed old/new/day triples, date meaning + docs, six strict fills, BIRLACOT NULL, isolated
resumptions NULL); `test_r4_chain_terminal_every_security_and_reversed_pair` (JBCHEPHARM directed
pair and old/new intervals, terminal every security); `test_r4_price_step_open_vs_prior_close_and_one_tick`
(one-tick helper, unadjusted open vs prior close for all 217 dated price steps, YESBANK evidence);
`test_r4_recomputed_diff_against_f4a7a1a8` (rebuilds old commit in temp, recomputes key diffs live).
The frozen `round3_diff.json` file-read test was replaced.

## Limits and what is not checked

- BSE website statuses/circulars, company press releases and live `corporate_documents` not checked;
  delisting reasons/successors remain mostly unknown (only 5 strong BSE-announcement matches;
  successors NULL). Master-only identities (906 no-price) remain identities only; 28 NSE-only small
  companies lack a name.
- ISIN dates: 63 transitions remain NULL with recorded reasons. Price steps use open vs previous
  close and a plausible split/consolidation ratio; an action matched by open-adjustment-on-ex-date or
  +/-5-day boundary proximity can still be a judgement call; the audit measures distance to first
  day new ISIN and price/action event dates, not corporate-action legal correctness for every row.
  One single-observed-ISIN company (`SEC_INE06IR`, NSE price feed still uses old ISIN while masters
  show a newer ISIN) has no observed transition; its chain terminal equals its own `isin_current`
  but its master-list membership was not forced to the unobserved master ISIN.
- IN9 DVR lines: TATAMTRDVR has two ISINs merged into one DVR security; DVR status follows exchange
  masters; linked parent mapping uses IN9 prefix -> INE<4> issuer code and is null if no ordinary
  parent exists. 174 IN9 partly-paid/other rows are in `other_instrument` with no identity chain.
- Results facts source duplicates (26,685 groups), unknown-date (325), unmatched (138) and
  period-missing (1,982) rows remain excluded and counted; 29/30 usable-before restatement pair
  supersession documented earlier. No check of exchange published Jan-2019 count beyond plausibility.
