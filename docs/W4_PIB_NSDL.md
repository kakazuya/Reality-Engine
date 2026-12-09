# W4 PIB catch-up & NSDL FPI dated store (T-286)

Fetcher: `reality_engine/ingestion/pib_nsdl_fetcher.py`
Store: `D:/RealityEngine/w4_sources/pib_nsdl_dated.db`
Tests: `reality_engine/tests/test_w4_pib_nsdl.py` (zero network, `tmp_path` only)

This fetcher never writes to `equity_intelligence.db`. That database's
`pib_releases` table already holds PIB 2021-01-01..2026-10-24; this
store covers PIB **2026-10-25..present** by default (any
`--pib-start/--pib-end` range works) plus the NSDL FPI history below.
All writes go through `reality_engine/ingestion/w4_store.py`
(`write_dated_store`, SSD Protocol A: build `<db>.tmp` with
journal/synchronous off, sorted rows, indexes after load, atomic
rename; W1 `build_run` plus `run_id`/`src_doc`/`src_row` provenance on
`dated_items`, `nsdl_fpi_fortnight_flows`, and `nsdl_fpi_daily_flows`)
— see `docs/W4_DATED_SOURCES.md` and `docs/SSD_WRITE_PROTOCOL.md`.

## Run

```
python -m reality_engine.ingestion.pib_nsdl_fetcher \
    --out D:/RealityEngine/w4_sources/pib_nsdl_dated.db \
    --pib-start 2026-10-25 --pib-end 2026-12-09 \
    --nsdl-start 2021-01-01 --nsdl-end 2026-12-09 \
    [--skip-pib] [--skip-nsdl-fortnight] [--skip-nsdl-daily] \
    [--daily-months N] [--pib-rss] [--delay 0.5] [--no-merge]
```

* `--daily-months N` re-anchors the daily range to the last N
  month-ends up to `--nsdl-end` (catch-up mode).
* `--pib-rss` additionally ingests the PIB RSS feed (titles +
  descriptions only, no release-page bodies).
* `--no-merge` overwrites the store; the default merges (below).
* Prints one JSON counts object (`pib`, `pib_rss`, fortnight/daily
  item and row counts, `out`).

Programmatic use: `run_fetch(out, pib_start=…, pib_end=…, nsdl_start=…,
nsdl_end=…, tagger=…, …)` returns the same counts dict. The HTTP hooks
(`list_day_fn`, `fetch_body_fn`, requests-like session objects with
`.get/.post` returning objects with `.text`) are injectable, which is
how the tests run with zero network.

## Sources and endpoints

### PIB (Press Information Bureau, English, Delhi)

Reuses `reality_engine/scripts/pib_feed.py` unchanged:
`session()`, `list_day(s, d)` (allRel.aspx day listing),
`fetch_body(s, prid)` returning `(posted_at 'YYYY-MM-DDTHH:MM', body)`,
`relevant(ministry, title)`, and `PAGE_URL`
(`https://www.pib.gov.in/PressReleasePage.aspx?PRID={prid}&reg=3&lang=1`).

* One `dated_items` row per listed release: `source_name="pib"`,
  `doc_kind="press_release"`, `timestamp_origin="source"`,
  `published_at` = the release page's "Posted On" stamp (minute
  precision, IST) or the listing date at midnight when no stamp/body,
  `url` = `PAGE_URL`, `title`/`body` from the listing/body fetch,
  `extra_json={"prid": …, "ministry": …, "release_date": …}`.
* Bodies are fetched only for `relevant(...)` releases; ceremonial
  gated-ministry releases without a policy word still land as
  title-only rows.
* `symbols_json`/`isins_json`/`sectors_json` come from
  `w4_store.CompanySectorTagger` over title+body (loaded read-only
  from the master DB by the CLI; fail-closed empty when unavailable).
* Optional RSS: `https://www.pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Reg=3`.

### NSDL fortnightly sector flows

* Listing: `https://www.fpi.nsdl.co.in/web/Reports/FPI_Fortnightly_Selection.aspx`
  (plain `requests.Session`, Chrome UA). `<option value="~/StaticReports/…">LABEL</option>`
  entries carry the report date in the label (e.g. `NOV 30, 2026`) and
  the static HTML path (e.g.
  `~/StaticReports/Fortnightly_Sector_wise_FII_Investment_Data/FIIInvestSector_Nov302026.html`).
  Only reports whose label date falls in `[--nsdl-start, --nsdl-end]`
  are fetched, with the selection page as `Referer`.
* Each report page (sector-wise AUC + fortnightly net FPI flows,
  Equity/Debt/Total) is parsed by header-label detection, not fixed
  positions: columns are matched on accumulated header text
  (`auc`/`net`/`investment` × `equity`/`total`), which handles both
  single-row headers (2021-style) and two-row spanned headers
  (2026-style `AUC …` / `Net FPI Investment …` over Equity/Debt/Total).
  Parenthesised negatives, `Rs.` prefixes and `-`/blank cells are
  handled; the `Total` row is dropped from the structured table
  (`net_total_cr` already carries the aggregate).
* Side table `nsdl_fpi_fortnight_flows`:
  `report_date TEXT, sector_name TEXT, auc_equity_cr REAL,
  auc_total_cr REAL, net_equity_cr REAL, net_total_cr REAL,
  url TEXT, content_hash TEXT, fetched_at TEXT`
  (`content_hash` = SHA-256 of the report HTML).
* One `dated_items` summary per report: `source_name="nsdl_fpi_fortnight"`,
  `doc_kind="fpi_fortnight_report"`, `published_date` = report date,
  `timestamp_origin="source"`, body summarising the top-5 sector
  inflows and top-5 outflows by net total, `sectors_json` = top-10
  sectors by absolute net total (or tagger output when a tagger
  matches), `extra_json` with `report_date`, `n_sectors`, `top_sectors`,
  `top_inflows`, `top_outflows`.

### NSDL daily FPI flows

* Endpoint: `https://www.fpi.nsdl.co.in/web/Reports/Archive.aspx`,
  POSTed once per month-end in range (the form returns every day of
  that month up to the chosen date). Same request shape as
  `reality_engine/scripts/fetch_nsdl_raw.py::fetch_daily`: fresh
  hidden fields from a GET, `txtDate`/`hdnDate` as `DD-Mon-YYYY`,
  `__EVENTTARGET="btnSubmit1"`, `Referer` set. `--daily-months N`
  fetches only the last N month-ends.
* Parser mirrors `load_market_raw.parse_nsdl_daily`'s 8-column table
  `(date, asset_class, route, gross_purchase_cr, gross_sales_cr,
  net_cr, net_usd_mn, usdinr)` with date/asset-class forward-fill;
  parenthesised negatives and `Rs.` prefixes handled.
* Side table `nsdl_fpi_daily_flows`:
  `trade_date TEXT, asset_class TEXT, route TEXT,
  gross_purchase_cr REAL, gross_sales_cr REAL, net_cr REAL,
  net_usd_mn REAL, usdinr REAL, url TEXT, fetched_at TEXT`.
* One `dated_items` summary per trade date:
  `source_name="nsdl_fpi_daily"`, `doc_kind="fpi_daily_flow"`,
  `published_date` = trade date, `timestamp_origin="source"`,
  `url` = Archive URL with `?date=<trade_date>`, body listing each
  asset/route net flow, `extra_json={"trade_date": …, "n_rows": …,
  "net_cr": …}` (net summed over `Total`-route rows when present,
  else over all rows for the day).

## Tables in `pib_nsdl_dated.db`

| table | contents |
|---|---|
| `dated_items` | Shared W4 schema (`w4_store.CREATE_DATED_ITEMS_SQL`): PIB releases + one summary row per NSDL forteport and per NSDL daily trade date. Sorted by `(published_date, source_name, content_hash)`, unique on `(source_name, url, content_hash)`. `timestamp_origin="source"` rows are publisher-stated times, usable at face value in 2021–2025 backtests. |
| `nsdl_fpi_fortnight_flows` | Structured sector rows, one per (report_date, sector). |
| `nsdl_fpi_daily_flows` | Structured daily rows, one per (trade_date, asset_class, route). |
| `w4_build_meta` | `run_id`, `script_path` (`reality_engine/ingestion/pib_nsdl_fetcher.py`), `built_at`, `notes`, `row_count`. |

Side tables are written through `w4_store.write_dated_store(...,
extra_tables={"nsdl_fpi_fortnight_flows": {"ddl": …, "rows": […]},
"nsdl_fpi_daily_flows": {"ddl": …, "rows": […]}})`.

## Incremental merge

Default (`merge=True`): if the store exists, existing `dated_items`
**and both side tables** are reloaded read-only via
`reality_engine.db.readonly.connect_ro`, combined with the new rows,
deduplicated (side tables on their natural keys above; `dated_items`
on `(source_name, url, content_hash)` by `w4_store`), and rebuilt
cleanly by Protocol A. Note `w4_store.merge_into_store` alone cannot
be used here: it rebuilds `dated_items` but drops `extra_tables`, so
this fetcher reads the side rows itself and passes the combined set to
`write_dated_store`. Re-running the same fetch is therefore a no-op in
row counts, and a `--skip-*` run never deletes rows from the skipped
source family. `--no-merge` overwrites from only the newly fetched rows.

## Verification

```
python -m pytest -q reality_engine/tests/test_w4_pib_nsdl.py
python -m reality_engine.scripts.ssd_write_lint reality_engine/ingestion/pib_nsdl_fetcher.py   # 0 findings
```

Tests are zero-network (`tmp_path` stores only): fake PIB day/body
hooks, fake NSDL sessions serving selection/report/Archive fixtures in
both 2021-style (single-row headers) and 2026-style (spanned two-row
headers) shapes, merge preservation of both `dated_items` and side
tables, and the SSD lint.

Inventory: `reality_engine/scripts/data_inventory.py` includes `docs/W4_PIB_NSDL.md` and `docs/W4_RBI_ARCHIVE.md` in `DOCS` so `nsdl_fpi_fortnight_flows`, `nsdl_fpi_daily_flows`, and `dated_items` appear as documented in `tasks/DATA_INVENTORY.md`.
