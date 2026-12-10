# T-314 worker brief: annual 4Q/8Q forecaster variant for a 2016-2020 history

Ticket: T-314. Orchestrator: W2 (log `D:/RealityEngine/objective/W2_log.md`, read its last 6 lines first: coverage and design).
IST times from `python -c "import datetime as d;print(d.datetime.now(d.timezone(d.timedelta(hours=5,minutes=30))).strftime('%F %H:%M'))"`.

## Why
Strategy tests need regimes before 2019 (the 2018-19 small-cap fall). The W2 quarterly forecaster
(`reality_engine/research/growth_forecaster.py`, `forecaster_targets.py`, doc `docs/research/GROWTH_FORECASTER.md`) starts
in 2019 because `truth_2026-12-11` holds no quarterly results known before 2019-01-11. Before 2019 we have:
- `D:/RealityEngine/w4_sources/results_2010_2020.db` `quarterly_results` (22,401 rows, 355 entities, published_at from NSE,
  revenue_cr / pat_cr; detail_format 'none' rows have no values). **Survivor-only**: 0 of its 355 companies stopped trading
  before 2026, versus 22% of the real 2014-20 universe.
- T-313 (Colab open-model extraction of 2010-2020 annual reports) will add annual lines for ~2,000-2,600 companies a year
  in 1-2 days, in a new store `D:/RealityEngine/w4_sources/ar_extract_vllm_2010_2020_<day>.db`, table `extracted_rows`
  (schema in `reality_engine/ingestion/ar_extract_vllm.py` `_CREATE_ROWS`: measure, value, unit, scale, period, period_kind,
  basis, status, published_at, isin, ...). Only rows with an accepted status may be used (read `read_gate` / the loader docs).
- Shareholding `shp_2015_2020.db` (promoter % from 2016, 1,797 entities incl. 284 delisted), prices/deals/FII flows from
  2010 and NSE insider from 2015-11 in the snapshot.

## Do
1. New module `reality_engine/research/annual_forecaster.py` + tests `reality_engine/tests/test_annual_forecaster.py`:
   - **Universe grid** (survivorship-safe): month-ends 2015-12..2025-12, every entity with >=100 trading days in the
     prior 12 months in `px_daily` of `D:/RealityEngine/rebuild_2026-12/truth_2026-12-11.duckdb` (read-only), delisted
     names included. Never drop a company for missing fundamentals; features are NaN.
   - **Fiscal-year lines, point in time**: for each entity and fiscal year (Indian FY Apr-Mar), annual revenue and PAT with a
     `known_at`: (a) the sum of 4 quarters once all 4 are public (snapshot `results_key` via the same basis rules as
     `forecaster_targets.py`, and W4 `quarterly_results`), known at the 4th quarter's publication; (b) annual-report lines
     from the T-313 store at the AR's `published_at` (adapter that returns nothing when the store is absent); earliest
     public value wins; when two sources differ by >2% keep the earlier and write the conflict to a report. Same
     Consolidated/Standalone causal rule as `forecaster_targets.py` (do not mix bases within one entity's growth).
   - **Features at month-end t** (only facts known by t's 15:30 IST session, `factor_weights.pit_sessions`): last two known
     FY growth rates of revenue and PAT, PAT margin and its change, growth acceleration, size, momentum
     (12-1, 6-1), valuation on annual sales / PAT, NSE insider buying (reuse `forecaster_sources` helpers where they work
     before 2019; otherwise NaN), promoter % change from W4 shp, FII/DII market flows.
   - **Targets**: `target_rev_4q` / `target_pat_4q` = next FY over last known FY; `target_rev_8q` / `target_pat_8q` =
     FY+2 over last known FY; `known_date` = when the realising FY figure became public; blank unless known_date > t.
     Naive = last known FY growth carried forward. Same scaling for PAT as the quarterly model (`max(|pat|, 2% rev)`).
   - **Model**: reuse `growth_forecaster.fit_predict_expanding` (rank target, expanding monthly fit, `FIT_CUTOFF`
     2026-01-01, monotone option allowed with signs fixed in the doc first) on the annual feature panel; and
     `score_predictions` for scoring.
2. **Validation first (2021-2025, where quarterly data exists)**: score the annual variant on 2021-23 and 2024-25 against
   naive, and against the quarterly stable model's `score_rev_4q` / `score_pat_4q` on the same rows
   (`D:/RealityEngine/forecaster/stable_2026-12-11/predictions.parquet`). Report the IC loss from annual-only inputs.
3. **2016-2020 run** with the inputs available today (W4 quarterly + snapshot, no T-313 store yet): coverage by year of
   features and targets, split surviving vs delisted (an entity is delisted if its last px_daily date < 2026-01-01), and
   IC by year where targets exist. Say plainly that today's run is survivor-only where it relies on W4 quarterly data.
4. Outputs (new folder): `D:/RealityEngine/forecaster/annual_2026-12-11/` with `panel_features.parquet`,
   `predictions.parquet`, `fit_log.parquet`, `score_report.json`, `coverage_by_year.csv`, `fy_conflicts.csv`, and a CLI flag
   `--ar-store <path>` so the orchestrator re-runs it unchanged when the T-313 store lands.
5. Doc: new section "Annual variant (T-314)" in `docs/research/GROWTH_FORECASTER.md`: inputs, PIT rules, survivorship
   handling, validation table, coverage table, how to re-run with the AR store; code map line.

## Limits
Read-only on the snapshot and every W4 store; new files only in the output folder and your worktree. SSD protocol
(`docs/SSD_WRITE_PROTOCOL.md`): outputs are small parquet. At most 4 worker processes. Never tune on 2026 data; never
read returns, backtests or the ledger. Commit after each finished step on your worktree branch, prefix `T-314:`; do not
merge or push main.

## Acceptance (report each with command output)
1. `REALITY_DATA_ROOT= python -m pytest -q reality_engine/tests/test_annual_forecaster.py reality_engine/tests/test_growth_forecaster.py` pass (tests: a FY line is invisible before its known_at; a target is blank unless known_date > t; a delisted entity stays on the grid with NaN features; the AR adapter returns nothing when the store is absent and respects status; >2% conflict keeps the earlier value).
2. `python -m reality_engine.scripts.ssd_write_lint reality_engine/research/annual_forecaster.py`: 0 findings.
3. Validation table 2021-23 / 2024-25: annual variant vs naive vs quarterly model (IC, Q5/Q1 hit), rows used.
4. Coverage by year 2016-2020 (grid rows, feature coverage, target coverage, surviving vs delisted) and IC by year.
5. fit_log: 0 rows with max known date >= 2026-01-01; `python reality_engine/scripts/doc_gate.py` clean.

## Stop rule
If basis mixing or PIT dating of W4 rows cannot be made safe, stop and report the evidence. If a run exceeds 90 minutes, reduce and report.
