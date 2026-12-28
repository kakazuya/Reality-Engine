# January results calendar and rehearsal (T-266)

## Daily calendar

From the approved checkout after daily ingest and a fresh release table, run

```powershell
python -I -B reality_engine/scripts/results_calendar.py refresh --out D:/RealityEngine/results_calendar
```

This is the calendar step already in january-path-r2. Run one writer only. Do not also
register the standalone template `reality_engine/scripts/install_results_calendar_task.ps1`.
This branch carries the reader, template and five tests in
`reality_engine/tests/test_first_release.py` from f8751c326.
`reality_engine/scripts/build_first_release.py` uses that builder with a deferred import
of its daily receipt reader. Live builds still require the upstream feeds from january-path-r2.
The default builder must fail before writing if the price side file or receipt reader is missing.
`reality_engine/research/first_release.py` reads dated windows with
`reality_engine/research/freshness.py`. Live refresh refuses an absent, empty or stale table
or stale notices before replacing the calendar. Check the exit code and summary before use.
Only an explicit historical preview may pass `--as-of`. It bypasses live freshness.
A date by itself is midnight IST. This is a reconstruction from current stores.

The default cohort is D:/RealityEngine/experiments/cohort_10cr_20261224.csv.
Its 894 distinct ISINs each meet the Rs 10 crore floor on the supplied historical average.
Recheck five completed sessions before each planned close for forecast eligibility.
Alternate cohorts are allowed for research. They do not certify liquidity.

`reality_engine/scripts/results_calendar.py` now drops target and historical board notices
with missing, date-only, invalid or future publication times before choosing a revision.
It requires finite above-floor or at-floor turnover on the default cohort.
`reality_engine/tests/test_results_calendar.py` checks the change from expected to
announced to revised within two minutes and the floor. Project a prior-year meeting,
filing or BSE date to the nearest same weekday. Use up to six years for the range.
An estimate is for planning only. A public release blanks the deadline even if uncertain.
An empty current ISIN row cannot hide a release under an earlier linked ISIN.
A missing prior year stays unscheduled. Diff successive runs in refresh_log.jsonl.

26 December 13:00 IST preview, D:/RealityEngine/experiments/astra_jan_readiness_20261226/calendar.csv.
30 announced, 796 expected, 68 unscheduled. All 894 rows match results_calendar_20261226.
Held notices through 24 December. Historical release table first_release_20261226c has
no live freshness receipt. This preview cannot be used to authorise a forecast.

## Reproduce the sealed batch locally

```powershell
python -B -m pytest -q -s reality_engine/tests/test_january_pool.py
```

The rehearsal uses a temporary directory, synthetic notices and development panels,
the project exchange calendar, an automatic test release table, artificial closes and
simulated Drive receipt times. It never opens the production log or reserves FINAL.
At 09:30 IST on 5 January 2027 one notice for 6 January qualifies, one estimate does not.
The same forecast request returns the same receipt. Unlisted forecasts earn no credit.
Expect 4 seals (calendar, two forecasts together, automatic event, two outcomes together).
D1 and D5 stock returns are +3% and -1%, with separate index-relative moves of -2 and
+4 percentage points. The rebuilt log must give the same descriptive report.
The forecast seal uses a fixed test calendar UUID (integer 266). On this PC its SHA-256 is
`4aa2532d181993efb949c9431d15e098deabbb002f60fd26736f0b8793a51545`.

## Preparation interface

`reality_engine/research/january_pool.py` only prepares rows. Its `development_rates(folder)`
checks the original prob26 manifest, runtime freeze and the two compressed price-panel hashes.
The folder is D:/RealityEngine/controller/rnd/experiments/prob26. It only fits D1 and D5
development rows known by the January boundary. Weight dates equally and issuers equally
within a date. Retain strict positive frequency except for unanimous samples. Refuse a
sparse pool (under 50 observations or 10 issuers). Calibration remains unproven.

### Only the January writer can submit stock forecasts

The `prepare` function returns a preview and skipped reasons. Even an unchanged preview
is refused by `log_batch`. After approval, use the `january` command of
`reality_engine/research/forecast_cli.py` with `--inputs`, `--store` and `--remote`.
Use an initialised, stock-only log and its own remote. JSON has exactly two top-level
fields, `batch_id` and `inputs`. The latter contains only these fields.

| Field | Meaning |
|---|---|
| turnover | Object mapping ISIN to ISO session date to verified raw traded value in INR for the five completed sessions |
| benchmark | Fixed diagnostic benchmark as exported in prices |
| snapshot, snapshot_size | Source name and byte size |
| snapshot_created_at, git_commit | Timezone-aware timestamp and source revision |

`reality_engine/research/forecast_log.py` calls `log_january` under the writer lock.
It rebuilds the calendar from current stores, checks the reviewed runtime pin in
`reality_engine/research/baseline_pool.sha256`, calls the pinned pool on verified
development panels, and checks the release table again. A stock needs an announced
meeting, current ISIN coverage with state `none`, the approved exchange calendar,
and a seal strictly before the preceding session close. A release table replacement
during the calculation invalidates the attempt. The receipt records the digest,
runtime hash, exchange calendar hash, notice, meeting date and release coverage date.
An identical retry returns the existing seal without another forecast.
Never submit a replacement to rescue a miss. Keep inputs and skipped reasons.

The caller still verifies turnover, snapshot metadata and benchmark. The log cannot
detect a filing missing from the feeds. Drive timing and automatic outcomes still
control scoring. The daily task does not issue forecasts.
`reality_engine/tests/test_january_pool.py` exercises the command with a simulated
copy and refuses changed code, forged rows, an unknown quarter, stale or changed
evidence and a deadline crossed during preparation. The two stock scoring cases in
`reality_engine/tests/test_forecast_log.py` now enter through the same writer.

Independent review and a current release feed are pending. With 26 December's notices
the earliest announcement is for 12 January. No announcement yet qualifies on 5 January.
