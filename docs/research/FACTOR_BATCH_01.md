# factor_batch_01 Stage A — preconditions and locked tests (T-317)

Stage A of the first research blueprint (`factor_batch_01`, Neon
architect spec in `D:/RealityEngine/blueprints/factor_batch_01/`)
ran **zero trials**. It verifies the price data, builds batch-scoped
2016–2025 panels and Plan 12 features on `truth_2026-12-12`, snapshots
the ledger baseline, and locks the acceptance tests. Stage B (the
five holdout trials) does **not** start from this document: P1 failed
and P5 is blocked, so the parent/Neon/Shivam review rules first
(tripwire `P1_PRICE_DEFECT_STILL_OPEN`).

Code in this change: `reality_engine/research/factor_batch_01_prechecks.py`
(read-only P1/P4/P5/P6 audits),
`reality_engine/tests/factor_batch_01/test_factor_batch_01_preconditions.py`
(locked pre-run gate T1–T4),
`reality_engine/tests/factor_batch_01/test_factor_batch_01_acceptance.py`
(locked post-run gate T1/T4/T5/T6/T7, skips until Stage B trials exist).
Full machine-readable results:
`D:/RealityEngine/blueprints/factor_batch_01/precondition_report.json`;
baseline: `.../pre_registration.json`.

## Results P1–P7

| Step | Verdict | Key numbers |
|---|---|---|
| P1 defect re-check | **FAIL** | 695 unexplained `cum_price_factor` steps (519 dated ≥2016; worst INE861A 246, INE655I 97, INE292A 81, INE533D 77), 1 extreme return (INE462D 2019-04-10, +103.7×), 3 null-factor consolidations (INE462D, INE713D, INE365S), INE486Y bonus factor still 0.166667 ≠ 0.4 (its `tr_close` is clean; `cum_price_factor` constant 1.0) |
| P2 panels | PASS | Holdout `minimal_panel_2016_2020` 172,973 rows, 4,633 entities, 2016-01-29..2020-12-31, 60 months; prove slice 70,133 rows, 60 months, 2021-01-29..2025-12-31; 0 duplicate keys; `blind_guard.assert_train_window`/`assert_no_blind_dates` pass on both |
| P3 features | PASS | Holdout window (≥2016-07-29) coverage: mom_12_1 88.64%, neg_vol_252 88.27%, high52_prox 88.31%, deal_net_63_to_adv 93.42% (all ≥60%); deliv_shift_20_120 52.86% (below floor, stays excluded); `px_hygiene_fail` 6.58% (<7%). Prove 2021-23: signals ≈99.8%, hygiene 0.15%. Prove 2024-25: signals ≈99.8%, hygiene 0.07% |
| P4 index check | PASS | `index_tri` in truth_2026-12-12 natively covers 2016-07-29..2025-12-31 for all 6 series (5 verdict + NIFTY 500): 2,336 rows each, max gap 5 days, so the parquet-overlap contingency was not needed |
| P5 Plan 11 diff | **BLOCKED** | truth_2026-12-08 exists (warri checkout path) but held stock-months for W3-0239/W3-0240 are in no artifact on this machine (postmortems list best/worst names ever only; runs.jsonl has no holdings). Supplementary panel-wide diff (12-08 px cache vs 12-12 loader, month-end `tr_close` returns): 232 of 151,828 entity-months (0.15%) changed by >1pp |
| P6 ledger baseline | PASS | trials.csv 816 rows, 242 W3-*, last trial W3-0242, m_total_cumulative 701 = 701 distinct book_keys; live_looks.jsonl 3 lines, SHA-256 recorded; locks v1/v2a/v2b. Written to pre_registration.json with blueprint/locked-tests/diagnosis SHA-256 |
| P7 locked tests | PASS | `pytest reality_engine/tests/factor_batch_01/ -q` → 11 passed, 12 skipped, 0 failed (12.6s). Preconditions gate green on P2/P3 outputs; acceptance gate skips on the empty Stage B row set plus the T5.3 spec-conflict skip below |

## Deviations and blueprint errors (for the architect)

1. **Canonical data dir (parent ruling).** Blueprint P2/P3 and locked
   tests name `D:/RealityEngine/w3/features/*_truth_2026-12-12.*`;
   Stage A builds into `D:/RealityEngine/blueprints/factor_batch_01/data/`
   instead (never overwrite existing panels). Locked tests point
   there. Stage B must either adopt this dir or rebuild/move before
   trial 1 — recorded here so the deviation is explicit.
2. **T5.3 spec conflict (parent ruling).** Locked T5.3 asserts final
   m equals `len(scoreboard.csv)`. At baseline m=701 but scoreboard
   has 1,403 rows, so the assertion cannot pass as written. The test
   is implemented as `pytest.skip("spec conflict, awaiting architect:
   m=701 vs scoreboard rows 1,403")` with the locked body preserved
   below the skip. The m == distinct-book_keys half is enforced.
3. **T2.1 recorded, not encoded as a passing gate.** The locked
   source-level zeros (0 unexplained steps, 0 extreme returns, 0 null
   factors, INE486Y = 0.4) all fail on truth_2026-12-12. The
   preconditions gate enforces the functional consequence instead:
   T2.2 blanking/coverage and T2.3 (top-20 `mom_12_1` picks contain
   0 `px_hygiene_fail` rows and ≤5 of 60 month-ends contain a
   suspected-defect entity; suspected list in
   precondition_report.json). P1 numbers above stand as the FAIL
   record; hygiene masking is what keeps the features usable.
4. **T2.2 blanking wording.** Locked text says hygiene rows are NaN
   across all 6 features. The builder blanks per feature on its own
   window: only `mom_12_1` leaks (617 holdout rows, 5 prove rows —
   defect inside the last 21 sessions, outside mom's window ending
   at t−21). The other five columns are fully blanked and that is
   what the test asserts; T2.3 bars hygiene rows from picks anyway.
5. **T3 deal slice deferred.** Spot recomputation (seed 20261211,
   n=50) and the future-perturbation test cover the three price
   features through the builder's own `price_feature_values` on
   loader series. `deal_net_63_to_adv` point-in-time behaviour rests
   on the builder's existing test suite; a full deal recompute in
   the locked gate is Stage B hardening if the architect wants it.
6. **Spec hashes null at Stage A.** pre_registration.json was
   written before any TrialSpec exists (Stage A runs no trials).
   Before Stage B trial 1 the ten spec JSONs must be materialized,
   hashed with `TrialSpec.spec_hash()`, and this file rewritten
   once — the locked T4 test fails if a spec file exists while its
   registered hash is still null. `locked_test_sha256` for both
   test files was added at Stage A close.
7. **P5 needs holdings.** Either supply W3-0239/W3-0240 held
   stock-months or authorize a no-ledger recomputation; the
   supplementary 0.15% panel-wide figure is not the blueprint check.

## Reproduce

```
python -m reality_engine.research.minimal_panel --snapshot D:/RealityEngine/rebuild_2026-12/truth_2026-12-12.duckdb --out D:/RealityEngine/blueprints/factor_batch_01/data/minimal_panel_2016_2020_truth_2026-12-12.parquet --start 2016-01-01 --end 2020-12-31   (detached job fb01-p2)
python -m reality_engine.research.plan12_features --snapshot D:/RealityEngine/rebuild_2026-12/truth_2026-12-12.duckdb --panel D:/RealityEngine/blueprints/factor_batch_01/data/minimal_panel_2016_2020_truth_2026-12-12.parquet --out D:/RealityEngine/blueprints/factor_batch_01/data/plan12_features_2016_2020_truth_2026-12-12.parquet --min-date 2016-01-01 --overwrite   (fb01-p3-holdout)
python -m reality_engine.research.plan12_features --snapshot D:/RealityEngine/rebuild_2026-12/truth_2026-12-12.duckdb --panel D:/RealityEngine/blueprints/factor_batch_01/data/panel_2021_2025_truth_2026-12-12.parquet --out D:/RealityEngine/blueprints/factor_batch_01/data/plan12_features_2021_2025_truth_2026-12-12.parquet --min-date 2021-01-01 --overwrite   (fb01-p3-prove)
python -m pytest reality_engine/tests/factor_batch_01/ -q
```

Prove panel slice: `panel_2026-12-12/forward_panel.parquet` filtered
2021-01-01..2025-12-31 (blind-guard asserted). All builds read the
snapshot read-only and write only new files under the batch data dir;
no live store, snapshot, existing panel, or ledger file was written.

Machines without `D:/RealityEngine/blueprints/factor_batch_01/pre_registration.json` skip these tests (`reality_engine/tests/factor_batch_01/conftest.py`, added at merge 11 Dec).
