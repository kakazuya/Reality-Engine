# Historical baseline replay | Step 7

Synthetic implementation for T-266. Read-only price adapter. No trading, scheduled tasks or network calls. No outcomes are printed or published. Run from the repository root with:

    python -B -m pytest -q -p no:cacheprovider reality_engine/tests/test_baseline_replay.py reality_engine/tests/test_baseline_snapshot.py reality_engine/tests/test_baseline_split.py

The controlling documents are tasks/RECOVERY_PLAN_2026-12-25.md, tasks/FRAMEWORK.md and D:/RealityEngine/controller/rnd/baseline_probabilities_20261225.md. Another model family must compare this implementation with the note. Command must separately confirm the corrected 25 December snapshot before any price run. Do not substitute the earlier snapshot.

## Input contract

- Feed reality_engine/research/baseline_inputs.py a verified common exchange calendar with real close timestamps, historical ISIN membership and point-in-time data vintages. All times must carry an offset. One bar per session per series. The adapter must supply the version available at the cutoff, without future corrections. Missing or suspect levels stay invalid. Do not forward-fill or discard delisted names. A verified terminal return needs separate handling when no valid end close exists.
- The roster includes excluded names. Supply the applicable dated sector and any other framework exclusion. Each call, annual report and filed result needs both a public time and an independently recorded holding time. Missing either blocks that document. A historical absence of holding evidence must never be reconstructed from a later file timestamp.
- Weekly turnover means the five closing sessions through cutoff, in INR. A verified no-trade day can carry zero turnover. Missing turnover is unknown. The floor is inclusive at 100 million. Retain ADV for a separate 200 million slice. Sample standard deviation uses 60 consecutive daily simple returns on 61 valid adjusted levels. Equal volatilities use the lowest shared rank. Missing volatility falls back to sector.
- index_for requires the same common dates for all five total-return indices. It follows the note's listed tie order. The existing harness select_month instead breaks ties by index name. This difference needs review before integration. No harness behavior changed.

## Replay and scoring boundary

1. In reality_engine/research/baseline_replay.py, horizon_origins emits simulated seals immediately before the month-end close with the previous session as feature cutoff. Use results_origins with a dated calendar notice and sector/volatility features built across the full then-eligible roster. Feed every planned event, including misses, to the coverage ledger. Actual release times belong only in resolution. These origins are historical, never live seals.
2. Resolve with from_levels using the verified original release or month-end close. The long return subtracts the index fixed at origin. D1 and D5 use signed stock returns only. Endpoints use the supplied session calendar. Exact-close releases and invalid timing raise errors to quarantine. None means pending or unavailable and must have a separate status in the scorer. No observation may silently replace another. Late results and calendar errors need their own counts.
3. Pass replay the historical origins and only verified first-origin observations. Observations must come through the resolver. It selects the first seal per event and horizon. Every month refits using only earlier labels with both end and availability strictly before the boundary. The 72 monthly folds span 2021-26 subject to the split below. Earlier prices are feature history only. Eligibility is never based on maturity. Retain coverage(estimates) beside every future score, including exclusion counts. Do not pool those counts across models.
4. Methods are pooled, sector, sector plus volatility, and issuer history. Results drift uses the corresponding separate D1/D5 histories. Pool and sector groups need 50 rows and 10 issuers. Own history needs 12. A sparse sector-volatility cell falls back to sector then pool. A sparse own history goes to pool. Empirical probabilities and inverse-CDF quantiles weight dates equally and rows equally within date. Only unanimous probabilities use a half-count adjustment to respect the log's ban on exact endpoints. Record this choice and the five-session convention in the variant ledger before testing.
5. Step 4 owns the flat zero comparator, Brier and interval scores, date/issuer resampling, effective counts and reliability gates. All replay estimates default to descriptive only. Six and twelve months must remain descriptive on this evidence window. No promotion, trading or calibration claim.

The synthetic tests cover first-seal selection, strict purge, data latency, cold starts, sector fallback, benchmark choice, release timing, missing prices and exclusion counts. Only the schema and counts were checked on the real snapshot. Integration, historical execution and independent review of this revision remain pending.

## Price boundaries and split revision | 25 Dec

The command-approved scope of reality_engine/research/baseline_snapshot.py before independent approval is schema_counts alone. Use a read-only DuckDB file and the dated price_breaks.csv. The 25 December file has 13,962,105 px_daily rows, 18,505 index_tri rows and 474 action records. Counts do not certify data quality.

After approval, use read_actions and load_history for each entity through the appropriate vintage cutoff. Supply an independently verified known_at callback and dated calendar. Use the dated ISIN for identity checks, never a current symbol. Through each trade date apply its positive factor strictly to earlier adjusted fields including adj_volume and tr_close. Chain multiple factors. Preserve raw INR turnover. The break kind overrides any numeric field. Count resets at the first trade after a pause longer than 30 calendar days. Do not bridge either gap for volatility or outcome returns. Use resolve_counted and retain its counter including combined barriers and missing prices. Pass the same vintage to all features at a cutoff. Never reuse an outcome panel as an earlier vintage.

reality_engine/research/baseline_split.py follows the current canonical recovery plan, section "Train and test on different data". Dates below are forecast months inclusive, IST.

| Horizon | Fit | Tune | Final |
|---|---|---|---|
| D1 and D5 | 2021-24 | 2025 | 1 Jan-15 Dec 2026 |
| 6M | Jan 2021-Dec 2023 | Jul 2024-Jun 2025 | Jan-Jun 2026 |
| 12M | Jan 2021-Jun 2022 | Jul-Dec 2023 | Jan-Dec 2025 |

Mid-December means the 15th. Outcome windows include both closes and must finish before the next period begins. Gaps allow a prior label to mature but admit no new origins. Use only Replay.scorable rows by phase for scoring. Always include Replay.print_report plus the resolution counters. Invalid overlaps or late-publication checks raise LeakageError with the report. Counts are per horizon, including pending, missing and crossing rows. Historical trials already seen (results drift, bulk deals, 2026 price work) remain development evidence. No clean historical final claim.

### January pool binding (26 December, T-266)

FINAL remains closed pending independent approval. The historical method identity in
`D:/RealityEngine/controller/rnd/experiments/prob26/freeze.json` comes from rnd-prob26
`c6cd7ac59fedb5c59297098db489baf188b67e8b`. Keep the original feature file hashes as
provenance for those development inputs. They do not authorise a new panel build.
Use `Freeze.production(manifest["config"], manifest["digest"]).validate()` for a read-only check.
`reality_engine/research/baseline_split.py` also checks the current imported code, dates
and entire supplied method against the two reviewed byte layouts (Windows CRLF, LF)
in `reality_engine/research/baseline_pool.sha256`. A change needs independent review.
Both layouts use the same one-use filename under D:/RealityEngine/forecasts/final_seals.
Only an authorised replay may reserve it. An interrupted write consumes the attempt.
Do not delete receipts or move the registry. The legacy four-method freeze is test-only.
`reality_engine/research/baseline_replay.py` emits just the reserved methods.
`reality_engine/research/forecast_score.py` requires a matching pool receipt for final scoring.
The receipt attests to the method, not the identity of individual observations.
Synthetic checks in `reality_engine/tests/test_baseline_split.py` use temporary registries.

Final replay requires all four horizons together, each with usable fit, tune and final rows. Every report includes the registry path. Any override is marked test registry. Code cannot prevent deletion of a seal. Protect the default registry externally. The hash follows static project imports and package initializers, including benchmark.py. A changed dependency requires a new review. Variant empirical_unanimous_half_count uses (k+0.5)/(n+1) only for unanimous training histories.

Features.adv20 identifies the inclusive INR 20 crore subgroup. Each phase counts its eligible origins once per horizon. Only zero volume with zero INR counts as a verified no-trade day. Retain the original turnover. Missing or nonzero INR on zero volume makes the week incomplete and is counted under zero-volume mismatch. Never use these rows as return endpoints. Missing observations exclude gap and excluded origins. Each own-history estimate counts pairs of training windows sharing an outcome day, endpoints included. The report shows the maximum per horizon to avoid summing repeated fits.

Step 4 scorer owner (Sonnet) owns the separate index-relative D1/D5 diagnostic using the same start and end closes and the origin benchmark. Keep this diagnostic separate from the signed stock-return target. No final scoring before independent approval.

### Live freeze repair (26 December)

`reality_engine/research/baseline_split.py` includes the live
`january_pool.py`, `forecast_log.py`, `first_release.py`, `freshness.py` and
`reality_engine/scripts/results_calendar.py` with their static imports in the runtime hash.
The original development digest and registry name stay fixed. Updated CRLF and LF candidates
in `reality_engine/research/baseline_pool.sha256` require non-author review before release.
`reality_engine/research/january_pool.py` also detects replacement of its fit, rates or
preparation functions since import. `reality_engine/tests/test_january_pool.py` changes
source bytes and substitutes a constant-probability fit. Neither can supply a forecast.
This checks accidental drift in a trusted process. It cannot protect against an operator
who changes the pins and the verifier together.

`project_hashes` (`reality_engine/research/baseline_split.py`) hashes code with CRLF read as LF, so a checkout's line endings cannot break the seal (26 Dec 2026).
