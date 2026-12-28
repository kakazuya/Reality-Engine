# When quarterly results became public: two times (T-266)

One module owns this for every test, baseline, calendar and forecast log.
- Resolver: `reality_engine/research/first_release.py`
- Builder: `reality_engine/scripts/build_first_release.py` (read-only; same bytes on a second run)
- Tests: `reality_engine/tests/test_first_release.py`

No single "release minute" is guessed. Each company-quarter carries two times that err in opposite directions.

| Column | Meaning | A test may |
|---|---|---|
| `not_before` | the figures were certainly not public earlier | forecast before it; measure a reaction from `reaction_start`, the last close strictly before it |
| `public_by` | the figures were certainly public | use the figures from then; enter at `entry_open`, the first normal open strictly after it |

## Method
1. **Day** from the structured filing (`results_filings.board_meeting`, `broadcast_ts`, `dissem_ts`). Words are a second witness.
2. **`public_by`**: earliest of the filing's broadcast/dissemination time and a results-category or board-outcome notice whose own words name the quarter and say approved / enclosed / submitted / results for the quarter ended, on or after the printed board day. Never a press release, a generic outcome, an invitation or meeting notice, a delay, or trading-window text.
3. **`not_before`**: earliest notice that could hold the figures (outcome, results category, press release, presentation, figure words) from 00:00 of the board day up to `public_by`. No such notice: the start of that day.
   With several filings only those out by the first filing time count, and of their days the earliest; a day printed by a later filing is never used.
4. **Board day missing or doubtful** (on or before the quarter end, after `public_by`, or more than 10 days before it): the window is 3 trading sessions before `public_by` (and from the printed day if that is earlier).
5. **Looking further back** (only lowers `not_before`): an earlier notice that names the quarter's results; without a usable board day also any results-category notice or outcome that names no other quarter and is not plainly about another matter or a delay. A cut-off headline ("....") counts. Beside a usable board day such a loose notice counts up to 10 days before it.
   A doubtful day (for example a demerged company uploading its old parent's results again) puts `not_before` at the start of the window, and words beside it never set `public_by`.
6. `early_update_at`: preliminary sales or deposit numbers. A flag, not a release.

## States
| `state` | Meaning |
|---|---|
| `usable` | structured filing exists; at most one session close between the two times |
| `wide` | structured filing exists; two or more closes apart. Kept and counted; reaction tests skip it |
| `text_only` | no structured filing; `public_by` rests on words naming the quarter |
| `none` | a quarter expected (results calendar, or a gap between two known quarters) with no proof within 180 days |

`day_state`: `ok`, `missing`, `doubtful`. Both times lie within quarter end + 1..180 days.

## API
- `load_table(path=None)`: the one current table (`reality_engine/data/research/first_release.csv.gz`, not in git) as the index below, cached until the file changes. Absent: `FileNotFoundError` naming the build command.
- `release_window(isin_or_entity, period_end, as_of=None, table=load_table())`: the row, or `None` if absent or any of its evidence (`known_at`) is after `as_of`. Without a table it raises `ValueError`.
- `first_release(...)`: old name; adds `first_public_at` = `public_by`.
- `reaction_start(row, build_session_closes(dates))`, `entry_open(row, build_session_opens(dates))`. Weekend sessions count; a Muhurat evening is neither a prior close for that day nor a normal open.
- Only `usable` counts as proven. `wide`, `text_only` and `none` are shown with their state.

## January calendar checks (27 December 2026)

A results filing whose filed ISIN names another issuer than its trading symbol is added by `daily_results.py`,
held with `same_issuer=0` and listed under `flagged` in the receipt, so that company counts as released. A file that
cannot be read still fails the run and blocks the release table until it is dealt with. `build_first_release.py`
reads live filings by the trading ISIN in `filings_isin`, so a held row is credited to the company that traded it.

`build_first_release.py` imports `daily_results` when checking the default live filings
receipt. A missing or stale receipt cannot be replaced by a snapshot date.
`results_calendar.py` checks freshness on live refresh. For current and prior-year
meetings it accepts only notices timed to the second by the IST cutoff. A quarter
marked `none` under the current ISIN cannot hide a release under a linked retired
ISIN. The default January cohort requires finite average daily turnover of at least
INR 100 million. See `test_results_calendar.py` and `test_january_review.py`.
For historical query ownership rules see [PIT_ISIN.md](PIT_ISIN.md).

## Daily
From the project root. The evening command `january_daily` (docs/DEVELOPER_GUIDE.md, "January live path") runs it; by hand, after the results feed and the price side file:
```powershell
python -I -B reality_engine/scripts/build_first_release.py
```
It takes the newest `truth_*.duckdb` for the slow parts only (security master, BSE code map, older sessions). Filings come from the live `results_xbrl.db` (`--results-db`), board meetings from the live database, and the days after the price file from the side file of `price_tail.py` (`--tail`). `summary.json` carries `data_through`, the older of the side file's date and the last complete results run; the command refuses inputs more than one exchange session old, and a reader of today's releases passes `load_table(fresh_at=now)` (the results calendar does), which refuses such a table. The current table is replaced in one step and the last good one kept if the build fails or finds no release. Check of 26 December: from the same price file, the new inputs and the old ones give the same 102,767 rows (0 differences, also against the table of 26 December).

A company first listed after the price file was built is not in its security master: its filings stay unresolved until the next full rebuild.

## Rebuild elsewhere (checks, comparisons; add `--results-db none --tail none` to read everything from the snapshot)
```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -I -B reality_engine/scripts/build_first_release.py `
  --snapshot C:/Users/user1/Downloads/Info_Diffusion_Model/reality_engine/data/snapshots/truth_2026-12-26.duckdb `
  --bse-db C:/Users/user1/Downloads/Info_Diffusion_Model/reality_engine/data/bse_announcements.db `
  --eq-db C:/Users/user1/Downloads/Info_Diffusion_Model/reality_engine/data/equity_intelligence.db `
  --out-dir D:/RealityEngine/experiments/first_release_20261226c
```
Writes `first_release.csv.gz` and `summary.json` (counts by state and, for liquid company-quarters, by year). `price_eligible`: mean traded value of the 5 sessions before `not_before` is at least Rs 10 crore. No price or return is read.

## Coverage (build of 26 Dec 2026, liquid company-quarters by year of quarter end)
| Year | rows | usable | wide | text_only | none | usable % | median width, hours |
|---|---|---|---|---|---|---|---|
| 2021 | 2215 | 1590 | 503 | 83 | 39 | 71.8 | 0.14 |
| 2022 | 1765 | 1406 | 188 | 113 | 58 | 79.7 | 0.08 |
| 2023 | 2724 | 2567 | 52 | 71 | 34 | 94.2 | 0.03 |
| 2024 | 3094 | 2919 | 51 | 85 | 39 | 94.3 | 0.06 |
| 2025 | 3041 | 2947 | 46 | 36 | 12 | 96.9 | 0.1 |
| 2026 | 2655 | 2466 | 32 | 107 | 50 | 92.9 | 0.1 |
| all | 15494 | 13895 | 872 | 495 | 232 | 89.7 | 0.08 |

## Known limits
- The structured filing prints no board day for almost all 2021 quarters and about a third of 2022; those fall to the 3-session rule, hence more `wide` rows.
- Where the filing prints a later meeting day than the real one and the earlier notice does not name the quarter (or is more than 10 days older), `not_before` can be too late.
- A company with no structured filing and headlines that never name the quarter gets `none`.
- Headlines only: attachments are not read. Muhurat 2026-11-08 is not in the price table yet.
