# R-0020 reply to Shivam: why the earlier result said "no edge"

Your regional-language idea has never been tested. All tests used English only: the policy register reads English PIB releases, the press fetcher drops non-English titles, and no research code reads the regional PIB table. That table holds only 8,816 releases, from 26 Sep to 15 Oct 2026 (1,033 non-English ones are not translations), so no 2021-2025 regional history exists to test. The inventory's "2.3 million" is the highest release number, not a row count. Of state-government material we hold budgets, not state gazette notices.

What was tested, on English notices, 2021-2025:
- Growth forecaster: removing all policy features changes accuracy (rank IC) by +0.001.
- Event study: 401 distinct policy events, 150 scored. Company-level links failed all 6 checks. Sector-level links worked: exposed sectors beat matched controls over 24 months by +6.0% (t 2.8) in 2021-23 and +6.5% (t 4.1) in 2024-25; on cleaned events +12.0% and +11.2%, not yet fully checked (one placebo did not reproduce).
- As a monthly top-20 portfolio the sector signal made 8.5% a year, placebo p 0.95: a fail.

So "no edge" is true for company links and that portfolio format, not for sectors. Returns were also measured from the next month-end, a median 25 days late, so an early-reading edge could not show.

To settle it: backfill regional PIB and state notices for 2021-2025, measure how far each leads its English version, map substantive ones to companies by state, and test returns from the next day against matched controls and placebos.

## Sources

- Regional PIB rows: read-only query on `reality_engine/data/equity_intelligence.db`, 11 Dec 2026: `pib_ml_releases` COUNT = 8,816, release_date 2026-09-26..2026-10-15; 7,208 non-English, 1,033 of them with no `translation_of`. Inventory figure: `tasks/DATA_INVENTORY.md:135` counts by `MAX(rowid)` (`reality_engine/scripts/data_inventory.py:29-30`), and MAX(rowid) = MAX(prid) = 2,325,056.
- English only: `reality_engine/scripts/policy_register.py:4,79` (reads `pib_releases` + search-layer documents); `reality_engine/ingestion/policy_press_client.py:189` (drops non-English titles); only `reality_engine/scripts/pib_regional.py` touches `pib_ml_*` (grep over `reality_engine/`). English `pib_releases`: 75,361 rows, 2021-01-01..2026-10-24.
- Growth forecaster: `docs/research/GROWTH_FORECASTER.md:73,110` (policy ΔIC +0.001 over 2021-2025).
- Event study round 2: `docs/research/EVENT_SPOTTER.md:92` (22,455 generated -> 401 policy representatives -> 150 scored at 6m), table at `:94-121`, verdict `:160`, next-month-end start, median 25 days `:189`.
- Round 3 (cleaned events, 196 kept): `D:/RealityEngine/ontology/event_study_round3.json` (`sector_vs_placebos`: 24m +11.98% t 3.75; +11.22% t 6.04 on 3 months); status unmerged, shuffled placebo not reproduced: `D:/RealityEngine/objective/W7_log.md:133,136-137`.
- Portfolio test (Plan 14): `docs/research/TRIAL_SYNTHESIS.md:463,467`.
- State material: `policy_register.py:4` names Union/State budgets in the document store; no gazette table in `tasks/DATA_INVENTORY.md` (grep 'gazette').
- Backfill tool exists: `reality_engine/scripts/pib_regional.py:22` (`--start 2021-01-01`); it already stores each release's minute posting time (`:9-10`), which the lead measurement needs.
