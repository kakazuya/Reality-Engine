# Sealed forecast log and scorer (T-266)

Forecasts of quarterly-result reactions, sealed before the release, then described. It gives **no
verdict**: the report is always `descriptive`. A test of skill on enough data is a separate, later job.
Code: `reality_engine/research/forecast_log.py` (log, seals, `verify`, `rebuild`), `forecast_score.py`,
`forecast_cli.py`. Tests: `reality_engine/tests/test_forecast_log.py`.

## Rules

- **One forecast per (isin, results quarter, horizon, method).** Horizon `D1` or `D5`, event
  `results:<quarter end>`, `target` `excess_return` or `stock_return`. A row has `p_positive` (probability that the selected
  return is above 0) and, if wanted, `q10`, `q50`, `q90` of the same return in percentage points. There
  is no abstention. A further row needs `replaces` = the latest `forecast_id`; only the first is scored.
- **Clock:** `snapshot_created_at <= data_cutoff <=` time of sealing. No forecast at or after the event's
  `not_before`, or after an outcome. A batch clock earlier than the preceding batch is refused. Names (method, benchmark) with surrounding spaces are refused.
- **The seal files are the log.** `seals/seal_<n>.txt` holds the full rows of one batch as canonical JSON
  and the hash of the previous seal. The database holds the same bytes.
- **`init` is run once** and writes seal 1: the SHA-256 of the exchange calendar. Outcomes are refused with
  any other calendar file until `init --calendar <file>` seals the new one. A calendar with a weekday that
  is neither a session nor a holiday is refused.
- **One command = write, copy, check.** `init`, `log`, `event` and `outcome` save, copy each new seal with
  `rclone copyto --immutable`, then compare database, local seals and a fresh Drive listing. Offline or a
  failed copy prints `saved, copy pending` (exit 2); run `copy` later. A seal counts from the time Drive
  created it, so copy before the filing.
- **Repeating a command is safe:** same `batch_id` and same rows returns the first receipt and ids; same
  `batch_id` with other rows is refused. A JSON file with a repeated key is refused.
- **Event times** are two, both sealed: `not_before` (the figures were certainly not public before it) and
  `public_by` (certainly public at it), with `state` (`usable`, `wide`, ...). They come from
  `release_window(isin, period_end, as_of=)` of `reality_engine/research/first_release.py` (branch
  `first-release`, imported only when used); the fields read are `not_before`, `public_by`, `state`, and
  everything else it returns is sealed as evidence. An event is recorded only after the filing
  (`public_by <=` now). Install the January reader and freshness module together. Each automatic batch
  loads one table with `load_table(fresh_at=now)` (naive local IST for the session cutoff) and passes it
  as `table=` with the timezone-aware seal instant as `as_of`. A stale table refuses the batch.
  Both times must fall on days 1 through 180 after quarter end. Accepted states are `usable`, `wide`
  and `text_only`.
- **Window:** from the last session close strictly before `not_before` to the first (`D1`) close strictly
  after `public_by`; `D5` ends four sessions later. Closes are 15:30 IST; the evening Diwali session is left
  out. A session-based outcome needs an automatic event and `end session close <= known_at <=` now.
- **A company that did not file:** `"status": "no_filing"`, with no event, from the 46th day after the
  quarter ends (61st for March quarters). Both the batch and `known_at` must meet that IST date.
- **Prices** come from the price file (`--prices`: columns `date,id,close`, each once; `id` is the ISIN or
  the benchmark's name; path and SHA-256 are sealed). A line with more or fewer fields is refused; a blank
  close means none. The program picks the two dates and six values are never typed:
  `value = 100 * (end/start - benchmark_end/benchmark_start)`, in decimal to 6 places. Closes must already
  be adjusted for splits and dividends.
- **Manual entry** is possible only as `"source": "manual"` with a `reason`. Each scored row that used
  one is counted and listed in the headline line. Manual prices must be for the dates the program states.

## January stock target (26 December 2026)

One target per store. The January pool requires **stock_return** in a separate log,
with the calendar's `seal_by` timestamp (15:30 IST) on each forecast.
Use `forecast_cli january --inputs ... --store ... --remote ...` after approval.
Only `log_january` generates these rows. It accepts inputs only, computes the pool,
checks current automatic release evidence and refuses replacements. Passing stock
rows to `log_batch` or CLI `log` is refused. The input contract is in JANUARY_READINESS.md.
`reality_engine/research/forecast_log.py` refuses a local seal at or beyond that close.
For this target the scored value is 100 × (end / start − 1). The same four prices also give
`diagnostic_excess_return`, preserved separately. Existing `excess_return` stores keep their format.
`reality_engine/research/forecast_score.py` labels the target and requires the Drive copy before
both the deadline and actual entry close. An unproven, late, exact-close or non-usable stock
window earns no resolved credit or comparison. The headline retains worst-case treatment.
`reality_engine/tests/test_forecast_log.py` checks opposite stock and relative signs,
a copy at the deadline, a release bringing entry forward and a wide window.
See [January readiness](JANUARY_READINESS.md) before using the examples below.

## Scoring

One table per method and horizon. The second set (`without_wide`) excludes every known non-usable
window, including `text_only`, from the tables and base-rate comparisons. Unknowns remain at worst
case. Both sets use the same bound. The resolved-only diagnostic includes listed outcomes with
a fitting window even if forecast timing is unproven. Use the worst-case headline for comparisons.
 **Only automatic events authorize prices.** Recording and replay in `reality_engine/research/forecast_log.py`
require the latest automatic `release_window` for every session-based outcome, including manual prices.
A typed event alone gives `timing_unproven`, a named worst-case row with no price or resolved-only score.
Record an automatic revision before submitting the outcome. A typed revision cannot move the price
dates, remove a forecast or change membership in `without_wide`.

**Changed automatic windows.** If an automatic revision changes the required sessions,
`reality_engine/research/forecast_score.py` lists the stale forecast by name and keeps it at worst
case. Its old price contributes to neither the interval bound nor resolved figures. Both comparisons
omit that key until a corrected outcome with `revision_of` is recorded and listed. Moving the
event back does not revive an invalid price. An unlisted outcome also stays out of comparisons.

**Prelaunch compatibility (26 Dec 2026).** The production directory `D:/RealityEngine/forecasts`
was absent at this check. No legacy migration is provided. Verification and rebuild refuse old
synthetic prices without an automatic window or with sessions chosen from a conflicting typed time.

**Nothing leaves the score.** The only removal: the latest automatic event row on Drive puts `not_before`
at or before the time the forecast was made; it is listed by name. Lateness uses the earliest `not_before`
of all automatic event rows on Drive, so a revision never makes a late seal on time.

A row uses its real outcome only if it is `resolved` and proven: forecast seal on Drive before
that earliest `not_before`, automatic event row on Drive, outcome row (the latest one) on Drive, and its window still fits the latest
release window. A `no_filing` row needs no event. Every other row (`void`, `suspended`, `delisted`, `no_price`, `no_filing`, `missing`,
`unproven`, `timing_unproven`, `unchecked`, `late_seal`, `unlisted_outcome`, `stale_outcome`) takes its **worst outcome**:

- probability: `y = 1` if `p < 0.5`, else `y = 0`;
- range: a miss, with loss `(q90 - q10) + 10*max(q10 - y*, 0) + 10*max(y* - q90, 0)`, where `y*` is `-B`
  or `+B`, whichever costs more, and `B = max(100, largest |outcome| sealed on a still-valid window)`.
  Ordinary price revisions retain earlier extremes. Invalidated windows can shrink `B`.

Each table prints forecasts, scored, worst-cased, every state, Brier, log loss, coverage and interval
loss with the worst case, the same for resolved-only rows, probability bands, and the counts of issuers,
release days and issuer-quarters. Below the tables: forecasts whose release window is not `usable` (scored
like the others, listed by name), every replaced, late or unlisted forecast and unlisted event or outcome,
and every revision. Figures weight issuers equally within a date (date sealed, IST), then dates equally.
`B` in `score_replay` counts only observations available at the cutoff.

**Excess-return base rate.** Put the base-rate rows in the same `forecasts.json` with `data_used.method` =
`base-rate` and the same isin, event, horizon and benchmark; the same `log` command seals both. The report
then prints, for each method and horizon, one line beside `base-rate` on their common keys: both Brier
figures and the difference (negative = lower than the base rate), with worst case and resolved only.

### Regression changes (26 Dec 2026)

In `reality_engine/tests/test_forecast_log.py`, two expectations changed.

- `test_window_and_manual_prices` now requires refusal until automatic confirmation. The report lists
  the typed event first and the manual outcome after confirmation, separately.
- `test_a_typed_time_earns_no_credit` now requires refusal without a new seal and a name only
  where the typed-only diagnostic previously printed a price and Brier.

`test_verify_replays_every_row` retains the typed row and adds automatic confirmation before tampering.
`test_release_day_commands` uses a stand-in automatic reader. Both retain their previous checks.
`test_a_copy_that_reaches_drive_after_the_filing_is_late` also checks automatic lateness.
`test_moved_window_needs_a_listed_correction` covers both price moves, comparison and rebuild.

## Release day (Windows PowerShell 5.1)

Run from the project root. Set these once per window. `RCLONE_DIR` **must be a remote** (`name:folder`),
used only for this log's seals. PowerShell does not stop at a failed command: check each result.

```powershell
$env:FORECAST_STORE = 'D:\RealityEngine\forecasts\forecast_log.sqlite'
$env:FORECAST_WORK = 'D:\RealityEngine\forecasts\work'
$env:RCLONE_DIR = 'gdrive_neo:RealityEngine/forecast_seals'
$env:PYTHONDONTWRITEBYTECODE = '1'
```

Once, ever:

```powershell
New-Item -ItemType Directory -Force $env:FORECAST_WORK | Out-Null
python -m reality_engine.research.forecast_cli init --store $env:FORECAST_STORE --remote $env:RCLONE_DIR
if ($LASTEXITCODE) { throw 'init did not finish' }
```

Once per season, the known ISINs:

```powershell
python -c "import json,sys; from reality_engine.db.readonly import connect_ro as c; json.dump([r[0] for r in c('reality_engine/data/equity_intelligence.db').execute('select isin from master_companies where isin is not null')], open(sys.argv[1],'w'))" "$env:FORECAST_WORK\isins.json"
```

1. Before the filing, log an excess-return batch. For January stocks use the separate command above.

```powershell
python -m reality_engine.research.forecast_cli log --store $env:FORECAST_STORE --remote $env:RCLONE_DIR --rows "$env:FORECAST_WORK\forecasts.json" --isins "$env:FORECAST_WORK\isins.json"
if ($LASTEXITCODE) { throw 'log did not finish' }
```

2. After the filing: event.

```powershell
python -m reality_engine.research.forecast_cli event --store $env:FORECAST_STORE --remote $env:RCLONE_DIR --rows "$env:FORECAST_WORK\events.json"
if ($LASTEXITCODE) { throw 'event did not finish' }
```

3. After the end session's close: outcome. Run again with `D5` rows four sessions later.

```powershell
python -m reality_engine.research.forecast_cli outcome --store $env:FORECAST_STORE --remote $env:RCLONE_DIR --rows "$env:FORECAST_WORK\outcomes.json" --prices "$env:FORECAST_WORK\prices.csv"
if ($LASTEXITCODE) { throw 'outcome did not finish' }
```

4. Check and score. Both fetch the Drive listing themselves.

```powershell
python -m reality_engine.research.forecast_cli verify --store $env:FORECAST_STORE --remote $env:RCLONE_DIR
python -m reality_engine.research.forecast_cli score --store $env:FORECAST_STORE --remote $env:RCLONE_DIR
```

`verify` exit 0 means the rows replay correctly and database, local seals and Drive hold the same seals.
It does **not** check that they arrived before the filing; `score` does.

Recovery after interruption: creation and rebuild publish a closed database via a same-directory
hard link (use NTFS). If the store exists but seal files are missing, run `copy`. If creation stopped
before publication and there are no seals, repeat init. Empty logs, missing append-only triggers,
duplicate Drive receipts and receipts preceding creation fail verification or rebuild.
Uploaders serialize independently of local writers. A conflicting listing stops the copy before upload.

Repair: `copy` remakes missing local seal files and sends what Drive lacks. If the database is lost or old,
download the seals and rebuild; `rebuild` refuses, naming the seals, unless the folder and a fresh Drive
listing hold exactly the same files. Run `copy` first if Drive is the one behind.

```powershell
rclone copy $env:RCLONE_DIR "$env:FORECAST_WORK\from_drive"
python -m reality_engine.research.forecast_cli rebuild --folder "$env:FORECAST_WORK\from_drive" --store "$env:FORECAST_WORK\rebuilt\forecast_log.sqlite" --remote $env:RCLONE_DIR
```

## Row files (UTF-8; a step is all rows or none and needs a new `batch_id`)

```
forecasts.json {"batch_id": "f-0105", "rows": [{"isin": "...", "event": "results:2026-12-31",
  "horizon": "D1", "target": "excess_return", "benchmark": "Nifty Smallcap 250", "sector": "IT",
  "p_positive": 0.62, "q10": -4, "q50": 0.5, "q90": 6, "data_cutoff": "2027-01-04T18:00:00+05:30",
  "data_used": {"snapshot": "...", "snapshot_size": 1, "snapshot_created_at": "2027-01-04T02:00:00+05:30",
                "method": "baseline-v1", "git_commit": "...", "input_hash": "..."}}]}
events.json    {"batch_id": "e-0105", "rows": [{"isin": "...", "event": "results:2026-12-31"}]}
  manual row:  {"isin": "...", "event": "...", "source": "manual", "reason": "...",
                "not_before": "2027-01-05T17:10:00+05:30", "public_by": "2027-01-05T17:10:00+05:30"}
outcomes.json  {"batch_id": "o-0106", "rows": [{"isin": "...", "event": "results:2026-12-31", "horizon": "D1"}]}
  no price:    add "status": "no_price"   (or another unresolved state above)
  non-filer:   add "status": "no_filing"
  manual:      add "source": "manual", "reason": "...", "prices": {"start_date": "2027-01-05",
               "end_date": "2027-01-06", "start_price": 100, "end_price": 103,
               "benchmark_start": 500, "benchmark_end": 501}
```

The step output prints the ids used in `replaces` and `revision_of`.

## Limits

- Without the Drive listing nothing proves timing, and a wholly rewritten store looks sound.
- A store rolled back together with its local seals is caught by the Drive listing, not without it.
- If Drive itself loses a seal, `rebuild` refuses; `copy` puts it back with a later creation time.
- A Drive file edited in place keeps its creation time. The hash then disagrees with the store unless the
  store was rewritten too; Drive's revision history is the check for that.
- A PC clock ahead of Drive makes `verify` refuse ("Drive time ... earlier than the seal was made").
- A false manual price is accepted; it is counted and listed. Check those names by hand.
- A false typed time earns nothing. A wrong automatic event is still believed; its evidence is sealed.
- The data snapshot named in `data_used` is recorded, not opened.
- `score_replay(estimates, observations, horizon=, cutoff=)` describes `baseline_replay` objects with the
  same worst-case rule; it has no seals, so it proves nothing about timing.

## Real Drive test, 26 Dec 2026 (test folder `forecast_seals_test_20261226`, rclone 1.75.1)

- Passed: `ModTime` is Drive's created time (a file with an old local mtime listed as new); `init`, `log`,
  `verify`, `score`, `rebuild`; a missing folder is refused.
- `rclone copyto --immutable` did NOT stop an overwrite: other bytes to an existing name returned 0 and replaced
  the file under the same id. The protection is our own check: `copy` sends only names Drive lacks and refuses a
  listed seal whose hash differs. Do not rely on the flag.
- Not run: two uploaders at once, trash and re-upload, a network cut, `event` and `outcome` (no release yet).
