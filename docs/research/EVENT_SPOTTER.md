# T-315 W7 event spotter: event study on 2021-2025

Code: `reality_engine/research/event_spotter.py` (`spot(event, as_of)`, `main()` event study).
Tests: `reality_engine/tests/test_event_spotter.py` (offline synthetic fixtures, `REALITY_DATA_ROOT=""`).
Outputs: `D:/RealityEngine/ontology/event_study.json`, `D:/RealityEngine/ontology/event_list.parquet` (no new store).
Inputs (read-only): `D:/RealityEngine/ontology/economy_graph.duckdb`, `D:/RealityEngine/ontology/economy_quantities.duckdb`, forward panel `D:/RealityEngine/t260_v5/forward_panel.parquet` (`ret_ex_6m/12m/24m`, the panel T-298 Trial 3 used).

## Round 1 results (run 2026-12-10, 2,211 s, single core; preserved as `D:/RealityEngine/ontology/event_study_round1.json`)

Generated events: policy 22,455 (2021-2023: 11,263; 2024-2025: 11,192), commodity/FX 110 (commodity 105, FX 5; 2021-2023: 75, 2024-2025: 35). Graph-included events (pass the degeneracy guard): 10,573 at 6m (5,034 / 5,539 by half), 9,796 at 12m, 7,439 at 24m. Spreads below are event-month-clustered mean winners-minus-losers excess returns; t is Newey-West on the monthly series; hit = share of events with winners > losers; w-u = winners minus universe.

| half | horizon | method | events | months | median exposed | spread | t | hit | w-u |
|---|---|---|---|---|---|---|---|---|---|
| 2021-2023 | 6m | graph | 5034 | 36 | 79 | -2.60% | -2.26 | 0.439 | -0.69% |
| 2021-2023 | 6m | sector-only | 5034 | 36 | 79 | -2.48% | -1.72 | 0.419 | -1.21% |
| 2021-2023 | 6m | shuffled | 5034 | 36 | 171 | -2.28% | -1.38 | 0.513 | -0.37% |
| 2021-2023 | 6m | shifted | 3463 | 24 | 84 | -1.78% | -1.75 | 0.530 | +2.22% |
| 2021-2023 | 12m | graph | 5034 | 36 | 79 | -5.58% | -2.67 | 0.447 | +4.67% |
| 2021-2023 | 12m | sector-only | 5034 | 36 | 79 | -1.93% | -0.84 | 0.474 | +2.76% |
| 2021-2023 | 12m | shuffled | 5034 | 36 | 171 | -3.08% | -1.10 | 0.419 | -0.84% |
| 2021-2023 | 12m | shifted | 3463 | 24 | 83 | -1.31% | -1.37 | 0.530 | +10.72% |
| 2021-2023 | 24m | graph | 5034 | 36 | 78 | -5.22% | -3.11 | 0.540 | +16.15% |
| 2021-2023 | 24m | sector-only | 5034 | 36 | 78 | +5.38% | +1.21 | 0.535 | +11.29% |
| 2021-2023 | 24m | shuffled | 5034 | 36 | 168 | -3.64% | -1.77 | 0.427 | +5.26% |
| 2021-2023 | 24m | shifted | 3463 | 24 | 80 | +3.92% | +2.13 | 0.586 | +31.75% |
| 2024-2025 | 6m | graph | 5539 | 24 | 118 | -1.54% | -1.61 | 0.487 | -1.45% |
| 2024-2025 | 6m | sector-only | 5539 | 24 | 118 | -0.61% | -0.41 | 0.540 | -0.19% |
| 2024-2025 | 6m | shuffled | 5539 | 24 | 283 | -0.39% | -0.53 | 0.467 | +0.06% |
| 2024-2025 | 6m | shifted | 6073 | 29 | 116 | -1.95% | -1.75 | 0.552 | -0.73% |
| 2024-2025 | 12m | graph | 4762 | 21 | 113 | -3.93% | -4.17 | 0.430 | -1.61% |
| 2024-2025 | 12m | sector-only | 4762 | 21 | 113 | -3.66% | -1.98 | 0.436 | +0.23% |
| 2024-2025 | 12m | shuffled | 4762 | 21 | 265 | -0.98% | -0.92 | 0.530 | +0.60% |
| 2024-2025 | 12m | shifted | 3926 | 21 | 115 | -5.24% | -3.67 | 0.452 | -1.32% |
| 2024-2025 | 24m | graph | 2405 | 10 | 113 | -7.89% | -7.55 | 0.389 | -5.07% |
| 2024-2025 | 24m | sector-only | 2405 | 10 | 113 | -6.56% | -4.52 | 0.437 | -1.46% |
| 2024-2025 | 24m | shuffled | 2405 | 10 | 267 | -7.36% | -2.37 | 0.519 | -0.37% |
| 2024-2025 | 24m | shifted | 1461 | 10 | 115 | -6.30% | -3.08 | 0.374 | -2.07% |

Sizing check (round 1): pooled Spearman(sized effect, actual +12m change) was +0.015 in 2021-2023 (n=3,235) and +0.071 in 2024-2025 (n=1,111); margin-unit rows -0.006 overall, revenue-unit rows +0.241 overall (+0.336 in 2021-2023, +0.039 in 2024-2025). No stable sizing relation.

Black-swan case studies (round 1, defects noted): Russia-Ukraine returned 0 exposed companies -- the anchor node `commodity:crude_brent` does not exist in the graph (edges sit on `commodity:crude`); fixed in round 2. Red Sea (1,140 exposed, manual sign -1): every score is <= 0, so "top winners" are merely the least-negative supplier neighbours (-0.5) -- winners/losers are not separated; round 2 reports exposed vs unexposed. Apr 2025 US tariffs (3,776 exposed) and Aug 2025 US tariffs on India (3,828 exposed) ranked by USDINR edges, but round-1 scores summed duplicate evidence edges (top scores +59/-59 are mention counts, not exposure); the mean-within-group aggregation fix landed with this commit and is exercised in the round-2 rerun.

**Round 1 verdict: FAIL (honest).** The graph spread is negative in all 6 half-horizon cells and below the sector-only baseline in all 6; 0 of 6 pass cells. The placebos are also mostly negative, so most of the round-1 spread is a confound common to every method (winners and losers differ systematically in size/liquidity/sector/edge count), not the graph's links. Round 2 attacks that confound directly: sign audit, neutralised (sector x size x edge-count bucket) spreads for all 4 methods, event dedupe, anchor fixes and a parallel spot -- with economics-fixed signs, never flipped after seeing results.

Note on code vs run: this commit's `event_spotter.py` already contains two post-round-1 correctness fixes found while reviewing the round-1 case studies (duplicate-evidence averaging instead of summing; Russia-Ukraine anchor `commodity:crude`). The tables above are the round-1 run's own output, preserved byte-for-byte in `event_study_round1.json`; the round-2 rerun below supersedes them.

## Purpose

When a policy change, world event or black swan arrives, the economy graph should quickly name which stocks gain or lose, size the effect, and the gain over 6 months to 2 years. (A) `spot()` returns that ranked, sized list for one new event with the graph path and source documents per company. (B) The event study below tests whether that ranking predicted forward excess returns on dated 2021-2025 events. T-298 found no monthly edge from ontology features over the W2 forecaster; this ticket tests the event-time use instead, per Shivam's 10 Dec framing (`tasks/OBJECTIVE.md` §8).

## Spotter (`spot(event, as_of)`)

Strict point in time: only dated edges, quantities and series with `known_at <= as_of` are used. Single documented exception: the 12 static `sector_io` priors (undated structural priors in the graph), treated as always-known -- the same exception T-298 used. Undated edges therefore never enter a 2021-2025 `spot()`: in the old graph those were the 44,538 rows labelled `supplier_customer` that T-315 showed to be transcript text-similarity peers (now `peer_analog` in `economy_graph.duckdb` (r2, live since 10 Dec)), plus the 2026-09-23 `competitor_peer` block. `wb_*` macro series (all stamped known 2026-12-02) are PIT-dead and unused; the PIT-available series map is T-298's `COMMODITY_SERIES`.

Event dict: `node_id` (graph node), `event_type` (`policy`/`commodity`/`fx`/`black_swan`), `change` (1-month log change for commodity/FX; computed PIT from macro when absent), `sign` (manual black-swan anchors only), `label`.

Scoring -- sign from edge direction, size from held quantities, decay by hops:

| channel | path | score | sized effect (when quantity held) |
|---|---|---|---|
| policy direct (1 hop) | company -> policy_theme | `direction * weight` | none (`unit=rank_score`) |
| policy via sector (2 hops) | company -> sector -> policy_theme | `0.5 * direction * weight` | none |
| commodity buyer (1 hop) | company -> commodity, direction -1, non-producer sector | `-raw_material_to_rev * change` | expected margin fraction; rank fallback `-sign(change)*weight` |
| commodity producer (1 hop) | producer sector (Metals & Mining / Oil Gas & Consumable Fuels / Power) or direction >0 | `+change` | expected revenue fraction (full pass-through) |
| FX exporter/importer (1 hop) | company -> `commodity:usdinr`, direction +1/-1 | `direction * share * change` | `share` = PIT `export_share`/`import_share`; rank fallback otherwise |
| supplier 2-hop | company with no direct path, dated `supplier_customer` neighbour direct | `0.5 * mean(neighbour direct scores)` | none (same-sign propagation) |
| sector_io 2-hop | downstream-sector member with no direct path | `0.5 * upstream sector mean direct score` | none; sign flipped for commodity/FX (cost passed downstream), same sign for policy |

`policy_instrument` edges carry no company endpoint and are not scored. Direction-0 policy edges define exposure only and never carry a sign (round-2 sign rule): signed scores come only from `direction != 0` edges, and 2-hop groups propagate direct scores, so a direction-0-only company transmits 0. Duplicate evidence edges for the same company/node/path are averaged within their (channel, hop) group before groups are summed, so source-document mention counts do not masquerade as exposure size. Output columns: `company` (entity_id), `isin`, `company_node`, `score`, `sign`, `sized_effect`, `unit`, `hops`, `sector`, `path`, `source_docs`, sorted by score desc (entity tie-break).

## Events (mechanical, no hindsight picking)

1. **Policy events:** each dated `policy_theme` cluster in 2021-2025 touching at least 5 companies PIT (direct `policy_exposure` company edges plus sector edges expanded through PIT `sector_membership`). Same-theme edges within 5 trading days (~7 calendar days) are grouped into one event at the cluster's first date. Note on the data: only 7 themes touch >=5 companies through direct company edges alone; sector-mediated exposure is what makes the policy universe usable, and most W4/SEBI notice themes are unsigned (`direction=0`), which the study's degeneracy guard below handles explicitly.
2. **Commodity/FX shocks:** a PIT-available macro series whose 1-month log change has |z| >= 2 against its own trailing 36-month history of 1-month changes (only `known_at <= t` data; minimum history 60 changes for daily series, 12 for monthly). Event date = first date the move is known; a 30-day per-series cooldown keeps one event per move episode.
3. **Named black swans (case studies only, never in the pass test):** Russia-Ukraine (24 Feb 2022, `commodity:crude` PIT 1m change anchor -- the graph's crude node; `commodity:crude_brent` does not exist), Red Sea shipping (15 Dec 2023, `supply_theme:logistics` with manual sign -1; no shipping-cost series is held), Apr 2025 US tariffs (2 Apr 2025, USDINR anchor) and Aug 2025 US tariffs on India (6 Aug 2025, USDINR anchor). Every anchor is validated against the graph `nodes` table before use (`validate_anchors` raises on a missing node). Single-sign anchors (Red Sea, manual -1: every exposed score <= 0, so winners/losers do not separate) are reported exposed-vs-unexposed: mean 6m/12m excess returns of exposed ADV-universe companies minus the same month's unexposed ADV-universe mean. Anchors are the closest graph representation, documented per case in the JSON.

## Event study design

- For each event, exposed companies are ranked by `spot()` score. Winners = top quintile, losers = bottom quintile (ties broken by entity_id). Forward excess returns are the panel's `ret_ex_6m/12m/24m` at the first panel month-end strictly after the event date (the monthly-panel approximation to "from the next trading day"), restricted to ADV >= Rs 50 lakh names at that month. Winners-minus-universe is also reported (long-only cash book).
- **Degeneracy guard (outcome-blind, applied before any return is looked at):** an event-horizon spread is computed only when >=10 exposed companies have a forward return, >=5 have nonzero scores and scores take >=2 distinct values. Unsigned notice themes (all-zero scores) are generated and counted in `event_list.parquet` but cannot form a quintile spread. Placebos are evaluated on the graph-included event set (events passing this guard on graph scores for at least one horizon), with the same guards applied independently inside each placebo.
- **Event dedupe (round 2):** generated events are spotted on the graph first; events within the same calendar month whose exposed-company sets overlap by more than 50% (overlap coefficient |A∩B|/min(|A|,|B|) against the cluster representative, the earliest event) merge into that representative. Only representatives enter evaluation; `event_list.parquet` carries `is_representative`/`representative_id`/`reason=deduped_into:<rep>` for every generated event, and counts before/after are reported per half. Round 1's 22,455 policy events overlapped heavily (the same companies in many same-month events); dedupe is mechanical and outcome-blind (uses exposed sets only).
- **Neutralised spread (round 2, the pass-rule quantity):** per event, exposed companies are split into size terciles (panel market cap at the event's panel date, PIT) and edge-count terciles (dated graph edges incident to the company with `known_at <= t`), and labelled by sector (our label). Quintile winners/losers (per event, per method, from that method's own scores; sector-score labels for the sector-only baseline) are then compared inside matched `sector x size-tercile x edge-count-tercile` buckets within each event-month: each bucket with both a winner and a loser contributes (mean winner return - mean loser return), weighted by harmonic count 2/(1/nW+1/nL); the monthly neutralised spread is the weighted mean over buckets. Month series then aggregate exactly like the raw spreads (mean, Newey-West t, hit = share of months with neutralised spread > 0, median exposed from the contributing events). The same neutralisation is run on the sector-only, shuffled and shifted arms. Raw spreads are retained in the JSON (`results`, `pass_cells_raw`) for continuity with round 1; the pass rule below uses the neutralised spread.
- **Sign audit (round 2):** the earliest 5 included policy representatives and earliest 3 included commodity/FX representatives (by date) are re-spotted with full paths; top-3 winners and top-3 losers per event are stored in the JSON (`sign_audit`) and hand-checked in the round-2 notes below. Signs are fixed by economics before scoring and never flipped after seeing results; a significant negative neutralised spread would be reported as a finding (possible over-reaction / "sell the news"), not flipped into a pass.
- **Speed (round 2):** per-event spots run on a 6-worker spawn pool (graph/quantities/panel pickled once per worker via the initializer); `--workers` controls it, 1 = sequential. Round 1 took 2,211 s on one core.
- **Baselines:** (a) sector-only -- each company's score replaced by its sector-mean graph score (no company-level edges or quantities differentiate names; constant within sector); (b) shuffled-link placebo -- company ends of edges permuted within edge type, seed 42, dates/weights/directions untouched; (c) shifted-date placebo -- each event moved +12 months, re-spotted PIT at the shifted date.
- **Statistics:** per half (2021-2023, 2024-2025), spreads are averaged within event-month first (event-month clustering; overlapping events share returns), then the mean across months is reported with a Newey-West t-stat (`NW_LAGS` 5/11/23 by horizon) on the monthly series, the hit rate (share of events with winners > losers), event/month counts and median exposed companies.
- **Sizing check:** for graph rows with a sized effect, the sized effect is ranked against the actual change over the next 4 reported quarters approximated from the panel (+12 panel-months): log revenue change (`ttm_rev`) for revenue-unit rows, operating-margin change (`op_margin`) for margin-unit rows. Spearman rank correlation, pooled per half (and per unit where n >= 20).
- **Pass (W7 acceptance, round 2 form):** per half and horizon, the graph **neutralised** spread beats sector-only and both placebos (also neutralised), with t-stat > 2 on the graph neutralised spread. 2026 events are never generated, fitted or selected on; forward-return measurement for late-2025 events necessarily uses the panel's forward columns (24m returns for most of 2025 are not yet in the panel at all -- see results).

## Round 2 results (run 2026-12-10, 402.1 s, 6 workers; `event_study.json` is now the round-2 output, round 1 preserved in `event_study_round1.json`)

Counts: generated 22,565 (policy 22,455; commodity/FX 110) -> deduped representatives 420 (policy 401: 239 + 162 by half; commodity/FX 19: 11 + 8) -> graph-included representatives 150 at 6m (86 in 2021-2023, 64 in 2024-2025), 143 at 12m, 115 at 24m. Dedupe is aggressive because same-month sector-notice themes share most exposed companies; that is the mechanical rule working as specified, and the representative counts are reported so the shrinkage is visible, not hidden.

Neutralised spreads (sector x size-tercile x edge-count-tercile matched buckets; event-month clustered; t = Newey-West on monthly neutralised spreads; hit = share of months > 0):

| half | horizon | method | events | months | median exposed | neutralised spread | t | hit |
|---|---|---|---|---|---|---|---|---|
| 2021-2023 | 6m | graph | 86 | 27 | 58 | -0.24% | -0.12 | 0.519 |
| 2021-2023 | 6m | sector-only | 86 | 20 | 58 | +3.16% | +0.99 | 0.500 |
| 2021-2023 | 6m | shuffled | 86 | 28 | 165 | -5.71% | -2.93 | 0.357 |
| 2021-2023 | 6m | shifted | 58 | 19 | 56 | -1.20% | -0.30 | 0.421 |
| 2021-2023 | 12m | graph | 86 | 27 | 58 | -2.31% | -0.64 | 0.444 |
| 2021-2023 | 12m | sector-only | 86 | 20 | 58 | +0.71% | +0.31 | 0.600 |
| 2021-2023 | 12m | shuffled | 86 | 28 | 164 | -6.78% | -1.76 | 0.321 |
| 2021-2023 | 12m | shifted | 58 | 19 | 56 | -18.60% | -5.11 | 0.263 |
| 2021-2023 | 24m | graph | 86 | 27 | 58 | -12.97% | -1.74 | 0.370 |
| 2021-2023 | 24m | sector-only | 86 | 20 | 58 | +5.96% | +2.78 | 0.600 |
| 2021-2023 | 24m | shuffled | 86 | 28 | 163 | -3.82% | -0.83 | 0.464 |
| 2021-2023 | 24m | shifted | 58 | 19 | 56 | -35.63% | -2.79 | 0.368 |
| 2024-2025 | 6m | graph | 64 | 18 | 68.5 | +0.95% | +0.73 | 0.611 |
| 2024-2025 | 6m | sector-only | 64 | 12 | 68.5 | +1.39% | +1.23 | 0.667 |
| 2024-2025 | 6m | shuffled | 64 | 20 | 275 | -0.22% | -0.50 | 0.400 |
| 2024-2025 | 6m | shifted | 80 | 21 | 71 | -1.94% | -0.97 | 0.571 |
| 2024-2025 | 12m | graph | 57 | 15 | 68 | +2.22% | +3.24 | 0.667 |
| 2024-2025 | 12m | sector-only | 57 | 10 | 68 | +3.70% | +2.53 | 0.800 |
| 2024-2025 | 12m | shuffled | 57 | 17 | 274 | -0.97% | -1.91 | 0.353 |
| 2024-2025 | 12m | shifted | 56 | 16 | 75 | -0.63% | -0.57 | 0.375 |
| 2024-2025 | 24m | graph | 29 | 8 | 68 | +2.19% | +1.48 | 0.500 |
| 2024-2025 | 24m | sector-only | 29 | 5 | 68 | +6.54% | +4.11 | 0.800 |
| 2024-2025 | 24m | shuffled | 29 | 8 | 275 | -3.53% | -1.61 | 0.375 |
| 2024-2025 | 24m | shifted | 25 | 7 | 84 | -1.37% | -1.85 | 0.286 |

Raw (un-neutralised) spreads on the deduped representatives (same event-month clustering; w-u = winners minus universe):

| half | horizon | method | events | months | median exposed | raw spread | t | hit | w-u |
|---|---|---|---|---|---|---|---|---|---|
| 2021-2023 | 6m | graph | 86 | 28 | 58 | -3.96% | -1.96 | 0.442 | -2.73% |
| 2021-2023 | 6m | sector-only | 86 | 28 | 58 | -2.17% | -1.35 | 0.500 | -1.44% |
| 2021-2023 | 6m | shuffled | 86 | 28 | 165 | -1.41% | -2.97 | 0.430 | -0.12% |
| 2021-2023 | 6m | shifted | 58 | 19 | 56 | -5.17% | -3.28 | 0.466 | -2.92% |
| 2021-2023 | 12m | graph | 86 | 28 | 58 | -5.91% | -1.67 | 0.419 | +0.13% |
| 2021-2023 | 12m | sector-only | 86 | 28 | 58 | -3.32% | -1.27 | 0.430 | -0.91% |
| 2021-2023 | 12m | shuffled | 86 | 28 | 164 | -2.52% | -2.38 | 0.488 | -0.99% |
| 2021-2023 | 12m | shifted | 58 | 19 | 56 | -10.27% | -3.55 | 0.448 | -1.76% |
| 2021-2023 | 24m | graph | 86 | 28 | 58 | -13.15% | -6.15 | 0.430 | -5.12% |
| 2021-2023 | 24m | sector-only | 86 | 28 | 58 | -7.60% | -2.00 | 0.430 | -4.64% |
| 2021-2023 | 24m | shuffled | 86 | 28 | 163 | +0.24% | +0.14 | 0.465 | -4.73% |
| 2021-2023 | 24m | shifted | 58 | 19 | 56 | -12.09% | -1.72 | 0.414 | +2.53% |
| 2024-2025 | 6m | graph | 64 | 20 | 68.5 | -1.79% | -1.82 | 0.438 | -1.80% |
| 2024-2025 | 6m | sector-only | 64 | 20 | 68.5 | -1.24% | -0.87 | 0.406 | -0.86% |
| 2024-2025 | 6m | shuffled | 64 | 20 | 275 | +0.40% | +0.74 | 0.594 | -1.53% |
| 2024-2025 | 6m | shifted | 80 | 22 | 71 | -0.07% | -0.04 | 0.525 | -1.69% |
| 2024-2025 | 12m | graph | 57 | 17 | 68 | -5.45% | -3.33 | 0.316 | -5.14% |
| 2024-2025 | 12m | sector-only | 57 | 17 | 68 | -5.37% | -2.57 | 0.351 | -2.67% |
| 2024-2025 | 12m | shuffled | 57 | 17 | 274 | -0.30% | -0.73 | 0.597 | -3.32% |
| 2024-2025 | 12m | shifted | 56 | 16 | 75 | -5.67% | -7.39 | 0.321 | -2.58% |
| 2024-2025 | 24m | graph | 29 | 8 | 68 | -8.74% | -5.98 | 0.379 | -8.66% |
| 2024-2025 | 24m | sector-only | 29 | 8 | 68 | -6.43% | -2.29 | 0.414 | -3.79% |
| 2024-2025 | 24m | shuffled | 29 | 8 | 275 | -4.40% | -2.68 | 0.414 | -8.36% |
| 2024-2025 | 24m | shifted | 25 | 7 | 84 | -11.20% | -2.53 | 0.120 | -12.49% |

Raw graph spreads stay negative everywhere, consistent with round 1's direction. Neutralisation shrinks the 2021-2023 6m graph spread from -3.96% raw to -0.24% neutralised -- most of the short-horizon round-1 spread was indeed the common composition confound -- but the 2021-2023 24m neutralised spread remains -12.97% (t -1.74), and the sector-only arm beats the graph arm in all 6 neutralised cells.

Sizing check (round 2, deduped representatives only): pooled Spearman(sized, actual +12m change) -0.443 (n=526; 2021-2023 -0.498, n=369; 2024-2025 +0.207, n=157; margin-unit -0.180, revenue-unit -0.433). No stable sizing relation; the pooled negative is driven by the first half on 19 commodity/FX representatives. Reported as found.

Sign audit (hand-checked, 5 policy + 3 commodity printed in full in the JSON `sign_audit`): signs match economics in all 8 events -- policy `direction=+1` favours direct (+1.0) and sector (+0.5) companies with supplier neighbours at half the direct score, `direction=-1` hurts them symmetrically (in the two all-negative events the "winners" are merely the least-negative 2-hop names, correctly ranked by decay); steel +22.8%: producers +0.228 revenue-sized top, buyers bottom; iron ore -15.9% and coal -52.1%: buyers top (rank fallback `+weight` / margin-sized), producers bottom at `-0.159` / `-0.521` revenue-sized. Two magnitude defects found, signs unaffected: (1) `raw_material_to_rev` outliers > 1 in the quantity panel produce absurd sized effects (steel-event loser sized -4.52, i.e. a 452% margin fraction; coal-event winner +1.00) -- documented here, not clipped after the fact; (2) several audited "policy" themes are notices/bulletins rather than shocks (e.g. the RBI weekly bulletin extract), a data-quality limit of the theme universe.

Black swans (round 2; anchors validated against `nodes`): Russia-Ukraine (24 Feb 2022, `commodity:crude`, +11.6% 1m): 296 exposed, producers top at +0.116 (e.g. INE103A, +71.1% 6m / +27.6% 12m excess), buyers bottom (e.g. INE043C -0.79). Red Sea (15 Dec 2023, logistics, single-sign so exposed-vs-unexposed): exposed beat unexposed by +7.49pp at 6m (+9.94% vs +2.45%, n=635 with returns) and trail by -1.38pp at 12m -- the manual -1 sign does not validate at 6m. US tariffs Apr 2025 (2 Apr 2025, USDINR -2.15%): 3,776 exposed; importers top (+1, INR appreciation helps importers), exporters bottom (-1). US tariffs on India Aug 2025 (6 Aug 2025, USDINR +2.97%): 3,828 exposed; exporters top (+1), importers bottom (-1) -- scores are now bounded mention-averaged values (+/-1), not round-1's +/-59.

**Round 2 verdict: FAIL (honest), 0 of 6 neutralised pass cells.** Neutralising removes the common negative confound: the graph neutralised spread is about 0 in 2021-2023 at 6m/12m (-0.24% / -2.31%) and mildly positive in 2024-2025 (12m +2.22%, t +3.24; 6m +0.95%, 24m +2.19%), while both placebos are flat or negative after neutralisation (shuffled -0.22% to -6.78%; shifted -0.63% to -35.63%). But the W7 acceptance test is graph-beats-sector-only, and the sector-only arm beats the graph in every neutralised cell (86 / 64 neutralised events by half; sector 24m +5.96% t +2.78 in 2021-2023 and +6.54% t +4.11 in 2024-2025, vs graph -12.97% and +2.19%). So the sector-level event mapping carries real signal and the company-level links currently add noise, not edge. The 2021-2023 negative neutralised 24m spread (-12.97%) is reported as a finding (graph-predicted winners underperformed matched losers over two years in the learn half), not flipped. No sign was changed after seeing results; the only post-round-1 code changes are the pre-registered round-2 items (direction-0 rule, duplicate-edge averaging, dedupe, neutralisation, anchor fix, parallel spot).

## Policy-signing pilot and event-quality diagnostic (11 Dec 2026, orchestrator)

**Pilot (not merged; outputs and the uncommitted signer code archived at `D:/RealityEngine/ontology/policy_signing_pilot/`).** 200 stratified `direction=0` W4 `policy_exposure` edges dated 2019-2025 (seed 7315). Reading each source text (Muse Ember 1.1 via OpenCode Go), only **1 of 200** could be signed: the texts are mostly SEBI adjudication orders against named individuals with BSE as the "exposed" venue, single-issuer credit-rating actions mapped to a whole sector, and committee/appointment notices, not sector-wide measures. A keyword script "signed" 86 (85 negative), all on words like *order*/*penalty*: false positives. Verdict: **no bulk signing**; the unsigned W4 policy edges are mis-exposures, not unsigned shocks. The worker hit a rate limit before writing its own report; the counts above are from its saved `pilot_200_with_signs.csv`.

**Event-quality diagnostic (post hoc, on the already-seen round-2 2021-2025 results; not a trial).** 401 of the 420 representative events are policy events. A label regex for case/rating/meeting/appointment notices flags 224 of them (145 in 2021-23, 79 in 2024-25), but only 15 of those carry 12m returns in the study (most are unsigned and drop out); the scored policy events are mostly substantive (e.g. AIDC cess, BCD exemption withdrawn, ATUF scheme, rail electrification) mixed with single-entity CCI/RBI case directions. Signed W4 edges sampled by hand include the same noise kinds (rating reaffirmations and committee meetings signed -1). So the sector arm's result rests on a mixed-quality event set. Because the per-kind raw spreads were looked at here, any event-universe filter chosen now is labelled post hoc in its pre-registration.

## Round 3 (pre-registered 11 Dec 2026 01:20 IST, before any round-3 run; filter choice is post hoc, see the diagnostic above)

Question: does the sector arm's edge survive on a clean event universe, and does the company graph beat it there?
1. **Event universe**: the round-2 generator and dedupe, then drop policy events whose label matches the case/rating/meeting/appointment regex `adjudication|settlement order|rating|crisil|icra|care ratings|meeting|committee|appoint|exemption order|order in respect|in the matter|penalty|show cause|debar|recovery|consent order` (case-insensitive), and policy events whose only exposure edges are `w4_dated_isin` (single-entity notices). Commodity, FX and black-swan events unchanged. Report counts kept/dropped per half.
2. **Graph arm entity collapse**: signed sum of a company's node scores (economics: exposures through several nodes add). min / mean / max reported as sensitivity only.
3. Everything else as round 2: sign rule, neutralised spread (size x edge-count terciles), sector-only arm with as-of panel sector, shuffled-link and shifted-date placebos, 6m/12m/24m, halves 2021-23 and 2024-25, pass = graph neutralised spread beats sector and both placebos with t > 2 in both halves. Also reported: sector arm vs both placebos (the claim Plan 14 relies on).
4. No 2026 events; blind periods untouched (`FACTOR_LOOP.md` rule 7). One run; counted.

## Limitations

- Policy direction is missing (`direction=0`) on most W4-dated edges; signed policy exposure comes mainly from `policy_events` (`direction_for_industry`) and RBI texts. Unsigned themes carry no ranking information and are excluded by the guard above, not silently zero-filled into quintiles.
- Dated `supplier_customer` edges before 2026 are sparse (4,494 with sector-resolved destinations; 2,593 company-to-company for panel companies). The 44,538 undated links that used to carry the `supplier_customer` label were transcript text-similarity peers, not supply links; since T-315 they are `peer_analog` in `economy_graph.duckdb` (r2, live since 10 Dec) (builder `reality_engine/research/economy_graph.py`, test `reality_engine/tests/test_economy_graph.py`). Real dated supply links pre-2026 are therefore ~4,500 edges (all destinations), and at hand-check precision only about a third of the ar_facts company-to-company edges are genuine supply transactions (see `docs/research/SUPPLY_LINK_COVERAGE.md`), so 2-hop supplier propagation is thin in 2021-2025.
- FX quantities (`export_share`/`import_share` in the monthly quantity panel) cover few companies; most FX rows fall back to the signed rank score from the graph edge direction.
- Producer sizing assumes full pass-through of the commodity change (`sized = +change`); it is an upper-bound revenue effect, stated as such.
- 24-month forward returns are unavailable in the panel for late-2024/2025 event months (price history ends before those horizons mature), so 24m cells for the 2024-2025 half rest on early-2024 events only. This is a data-maturity limit, reported with counts, not filled.

## Non-author check 1 (2026-12-10, Muse Ember max, read-only): PASS as documented negative result

Recomputed exactly: PIT inputs (12 undated `sector_io` rows only; 43,600 undated supplier edges excluded; latest event 2025-12-31), the steel and BharatNet per-event spots, all 12 graph/sector 2024-2025 cells (difference 0.000), dedupe 22,565 -> 420 events (0 mismatches), and the sign rule. On common months only (sector arm scored on the graph arm's universe), sector-only still beats the graph in all 6 cells. The honest FAIL (0 of 6) stands. Placebos were not recomputed. Caveats found by the check:

1. **Entity collapse keeps the LOWEST node score per company** (`event_spotter.py`, the `spot` scores dict in the per-event worker; 145 of 170 events in 2024-2025 have companies with several nodes). This rule was not pre-registered and is material: mean-collapse keeps sector ahead; max-collapse flips the 2024-2025 12m cell (graph +2.99% vs sector +1.09%). The overall FAIL holds under all three rules. Any next round must declare the collapse rule from economics before results (proposal: signed sum of node scores) and report min/mean/max as sensitivity, never pick the rule that passes.
2. Size and sector buckets use the panel's next month-end after the event (1-33 days later, median 25 days); forward returns also start there, so there is no leakage, but the event-day reaction before that month-end is not in the study.
3. The sign audit above prints node rows; the study scores collapsed entity scores (caveat 1).
4. `commodity:crude_brent` exists in `nodes` with 0 edges; Brent events anchor through `commodity:crude`.
5. The sector arm's 24m t +4.11 in 2024-2025 rests on 5 monthly points: indicative only.

## Monthly sector event feature for W3 (T-315, built 2026-12-10)

Code: `sector_event_feature(...)`, `monthly_sector_event_feature(...)`, `asof_sector_assignments(...)` and the `feature` CLI subcommand in `reality_engine/research/event_spotter.py`; tests in `reality_engine/tests/test_event_spotter.py` (`test_feature_*`, `test_asof_*`). Output: `D:/RealityEngine/ontology/w7_sector_event_feature.parquet` (columns `date`, `known_at`, `entity_id`, `isin`, `w7_sector_event_6m`, `w7_sector_event_12m`, `w7_sector_event_n12m`), keyed for `factor_loop --extra-feature` (see `docs/research/FACTOR_LOOP.md`). Build (351.7 s, 6 workers, fix-round rebuild):

```powershell
python -m reality_engine.research.event_spotter feature --out D:/RealityEngine/ontology/w7_sector_event_feature.parquet --workers 6
```

Pre-declared rules (fixed 10 Dec 2026 before any W3 trial; no panel return column enters any feature value, and no return was computed for this build):

1. **Events.** The round-2 study's deduped 2021-2025 representatives (policy + commodity/FX, same event dates) plus the 4 named black swans, plus 2019-2020 events from the same mechanical generators when the inputs allow (flagged by date only: months before 2021). Regeneration verified exact against `event_list.parquet` on (date, event_type, node_id): 22,565 generated (policy 22,455), 420 representatives. Extension: 2,408 generated in 2019-2020, 113 representatives (deduped within the extension range; calendar months are disjoint from 2021-2025, so this equals joint dedupe). Black swans scored 4 of 4. 516 of 537 representative/black-swan events carried sector scores into the windows under the fix-round-1 rule (516 events scored; the pre-fix build had 519).
2. **Scores.** Per event: `spot()` at the event date (strict PIT as in the study), the study's entity collapse (last node row per company in spot order, i.e. the lowest node score — see caveat 1 of the non-author check above; that caveat carries over to this feature), then sector means over exposed companies **grouped by their panel sector at the latest panel date on or before the event date** (fix round 1, 10 Dec: one taxonomy only, the panel's `sector` column — no graph fallback anywhere in the feature, and no label from a panel date after the event; companies with no panel row at that as-of date, or no sector label there, are excluded from the mean). The study's own sector arm keeps its original next-panel-date assignment; only this feature changed. Only sector-level scores enter the feature; no company-level edge differentiates two companies in the same sector-month.
3. **Monthly windows.** At each panel month-end `D` (2019-01-31..2025-12-31) a company takes its panel sector at the latest panel date on or before `D` (fix round 1; for panel rows this is `D` itself, and no panel row at or before `D` would be NaN): `w7_sector_event_6m` sums that sector's event means over events dated in `(D - 6 months, D]`, `w7_sector_event_12m` over 12 months, `w7_sector_event_n12m` counts the 12-month events scoring that sector. **NaN-vs-0 rule:** a sector unscored in the window gives NaN for that window's values (never imputed to 0); a scored sector whose means sum to 0 gives 0.0. Windows reaching before 2019-01-01 sum only the events the generators produced from 2019-01-01.
4. **Point in time.** `known_at` = `D` on every row; no event dated after `D` is used (unit-tested). Column names pass `factor_loop.reject_future_outcome_column` (unit-tested) and the file was join-checked through `pit_join_features` on five panel dates (2019-06-28, 2021-03-31, 2023-06-30, 2025-06-30, 2025-12-31; joined non-NaN share 76.2% on those dates). No strategy was run.

Counts (fix-round-1 rebuild): 83,778 rows, 84 months, companies per month min/median/max 464 / 1,021.5 / 1,521; non-NaN share 75.22% (6m) and 75.25% (12m, count); 2019-2020 rows 13,643 with 71.28% non-NaN on the 12m sum. Sectors by largest absolute mean `w7_sector_event_12m` over all company-months (overall mean +1.86): consumer_services +4.04, fast_moving_consumer_goods +3.78, services +2.79, construction +2.55, capital_goods +2.54. Vs the pre-fix file, 60,635 rows (72.38%) changed in at least one column (6m 56,835; 12m 60,381; count 34,603).

**Fix round 1 (10 Dec 2026).** Independent check found the first build's sector assignment was not point-in-time: 5,854 rows (7.0%) were fed by events whose sector grouping used the panel date *after* the event (the study's next-panel-date rule, correct for the study but a future label in a monthly feature whose `known_at` is the earlier month-end), and 73.5% of rows mixed in undated graph-fallback labels (`nodes.sector_ours`), whose taxonomy disagrees with the panel's for 12.9% of entities. The fixed rules above (panel taxonomy only; event means grouped at the latest panel date on or before the event; feature-month sector as of `D`) replace the sector part of rule 2 only — events, `spot()`, the study entity collapse, windows, the NaN-vs-0 rule and `known_at = D` are unchanged, and the study code path is byte-identical (5-event scores re-verified identical after the fix; 8-event sign audit still 0 mismatches). Covered by `test_asof_sector_assignments_latest_on_or_before_event` (future label after an event is never used; graph-fallback member excluded) and `test_feature_sector_as_of_feature_month`.

Panel note: the brief named `rebuild_2026-12/panel_2026-12-11/forward_panel.parquet`, but `event_spotter.py`'s `DEFAULT_PANEL` and the study's recorded inputs both use `D:/RealityEngine/t260_v5/forward_panel.parquet`; the build used t260_v5 so the event list and scores reproduce the study exactly (verified above and by the 8-event sign-audit recheck, 0 mismatches). The rebuild panel differs by 3 rows (99,281 vs 99,284); switching panels means re-verifying reproduction first.
