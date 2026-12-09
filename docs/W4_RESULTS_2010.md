# W4 quarterly results backfill 2010-2020 (T-301)

Standalone Protocol-A fetcher: `reality_engine/ingestion/results_2010_fetcher.py`.
Tests: `reality_engine/tests/test_w4_results_2010.py` (zero network, `tmp_path` only).
Store: `D:/RealityEngine/w4_sources/results_2010_2020.db` (default `--out`).

## Purpose

Point-in-time quarterly financial results for every NSE-listed company, quarter-ends
`2010-01-01..2020-12-31`: income-statement lines in INR crore, per-share figures, bank ratios,
and the quarterly shareholding + promoter-pledge block that NSE's HTML results pages carry
(a quarterly SHP and pledge series for 2010-2015, before the bulk SHP endpoint
`docs/W4_SHP_2015.md` starts). Every row says when NSE published it, never when we fetched it.

## Endpoints (verified live 2026-12-09)

1. Session: `GET https://www.nseindia.com` through `curl_cffi.requests.Session(impersonate="chrome")`
   (fallback `requests.Session`); cookies are refreshed on 401/403. `http_get(url)` is injectable for tests.
2. List: `GET https://www.nseindia.com/api/corporates-financial-results?index=equities&symbol=<SYM>&period=Quarterly`
   (symbol URL-encoded, e.g. `M%26M`). JSON list back to 2005. Keys used: `symbol`, `isin`, `companyName`,
   `fromDate`, `toDate`, `broadCastDate`, `filingDate`, `exchdisstime`, `consolidated`
   (`Consolidated` / `Non-Consolidated`), `audited`, `bank` (`N` / `B`), `indAs` (`Ind-AS New`, `Non-Ind-AS`, ...),
   `seqNumber`, `resultDetailedDataLink`, `xbrl`.
3. Detail, HTML: `resultDetailedDataLink` (`https://nsearchives.nseindia.in/archives/financial_results/financial_res_<SYM>_<id>.html`),
   present for the older filings (RELIANCE/SBIN 2013 checked; the exact cut-over year is not verified). XBRL: `xbrl` (`.../corporate/xbrl/INDAS_*.xml`, `BANKING_*.xml`),
   a value ending in `/-` means none filed. Later filings (RELIANCE 2019, SBIN 2018-2020 checked) have XBRL only.

HTML is tried first; XBRL is the fallback when the HTML link is missing, fails or parses to nothing.
A 404 is final (not retried). A filing whose detail cannot be read is still stored (`detail_format='none'`,
financial columns NULL) and counted in `symbol_status.n_detail_fail`.

## Point-in-time rules

- `published_at` = first parseable of `broadCastDate` -> `filingDate` -> `exchdisstime`, written
  `YYYY-MM-DDTHH:MM:SS` (`17-Jan-2014 14:29:02` -> `2014-01-17T14:29:02`; a bare date gets `T00:00:00`).
  `published_date` is its date part; `timestamp_origin='source'`. `fetched_at` is stored but never used as a date.
- A filing with no parseable `published_at` or `toDate` is skipped (counted, not stored).
- Filings are kept when the quarter-end `toDate` is in `[--start, --end]` and the period (`fromDate`..`toDate`)
  is at most 110 days; cumulative / half-year / annual rows are dropped.
- Revisions are distinct rows: the filing key is `(symbol, quarter_end, consolidated, audited, seq_number, published_at)`.
  Standalone and consolidated filings of the same quarter are separate rows (`consolidated` = `Standalone` /
  `Consolidated`; NSE's `Non-Consolidated` is normalised to `Standalone`).

## HTML parsing (`parse_results_html`)

NSE's page is one `Description | Amount(Rs. in lakhs)` table with a **single value column** (the current quarter).
Rows are read flat (`<tr>` -> cells); the label is the first cell with letters, the value the first non-empty cell
after it. Labels are lowercased and leading serials (`(a)`, `a)`, `1.`, `-`) are stripped; for each field the regexes
are tried in priority order and the first row with a value wins. Reading stops at the `Segment Reporting` block
(it repeats `Net sales` and `Total Profit Before Tax`).

| Column | Label (priority order) |
|---|---|
| `revenue_cr` | `Total income from operations (net)`; `Net sales/income from operations`; `Revenue from operations`; `Net sales`; `Income from operations`; banks `Interest Earned`; else `Total Income - Other income` |
| `other_income_cr` | `Other income` |
| `total_income_cr` | `Total Income` (not `...from operations`); else `revenue + other income` |
| `operating_profit_cr` | `Profit/(Loss) from operations before other income, finance costs and exceptional items`; banks `Operating Profit before provisions and contingencies` |
| `depreciation_cr` | `Depreciation and amortisation expense` |
| `ebitda_cr` | `operating_profit + depreciation` (depreciation absent -> operating profit alone) |
| `finance_costs_cr` | `Finance costs`; banks `Interest Expended` |
| `pbt_cr` | `Profit ... before tax` |
| `tax_cr` | `Tax expense` |
| `pat_cr` | `Net Profit ... after taxes, minority interest and share of profit/(loss) of associates`; `Net Profit ... for the period`; `Net Profit ... after tax` |
| `paid_up_equity_cr` | `Paid-up equity share capital` |
| `face_value`, `eps_basic`, `eps_diluted` | `Face Value`; `Basic` / `Diluted` (after-extraordinary preferred, else before) |
| `gross_npa_pct` | an NPA `%` row labelled `Gross` and not `Net` |
| `npa_pct_ambiguous` | the filing's `% of Gross/Net NPA` row: kept as filed, **not** assigned to gross or net |
| `capital_adequacy_pct`, `roa_pct` | `Capital Adequacy Ratio`; `Return on Assets` (NULL for non-banks) |

Units: the page's unit (`Rs. in lakhs`, default lakhs) is divided into crore: lakhs / 100, crores / 1.
EPS, face value, per cent and share counts are never scaled. `-` and `Nil` are NULL, not zero (nothing is invented).
`parse_note` records the unit and layout (`banking` / `non-banking`).

### Part II shareholding (`results_part2_shp`)

Banking pages name every row (`Public Shareholding (%)`, `Promoter & Promoter group Shares Pledged / Encumbered
(as a % of total shareholding ...)`, `...Non-encumbered ...`) and are matched by name. The non-banking layout repeats
`Number of shares` / `Percentage of shares (...)` and NSE's HTML lists those rows **out of order** (for example the
Part II headers sit inside the expenses block, and the non-encumbered share count appears before its header), so they
are assigned by position: three `Number of shares` rows = public, pledged, non-encumbered; two
`% of the total shareholding of promoter` rows = pledged, non-encumbered; two `% of the total share capital` rows =
pledged, non-encumbered. Checked on RELIANCE Dec-2013 (54.69 public + 45.31 promoter = 100) and BAJFINANCE.
`promoter_pct_of_total` = pledged % of total + non-encumbered % of total (a pledged `-` counts as 0 in the sum only).

## XBRL parsing (`parse_results_xbrl`)

ElementTree, namespaces stripped. NSE's instances do **not declare** the plain contexts: `OneD` is the current quarter,
`FourD` the year-to-date, `OneI` the instant; only dimensional (segment / expense-breakup) contexts are declared and those
are never read. Flows use `OneD`; paid-up capital and face value use `OneI`, then `OneD`; if `OneD` is absent a declared
non-dimensional duration ending on the quarter-end and lasting 80-100 days is used. Monetary concepts are raw INR, divided by
`1e7` for crore. Bank ratio concepts (`PercentageOfGrossNpa`, `ReturnOnAssets`) are fractions and are multiplied by 100.

Concepts: `RevenueFromOperations` / `InterestEarned`, `OtherIncome`, `TotalIncome` / `Income`, `FinanceCosts` / `InterestExpended`,
`DepreciationDepletionAndAmortisationExpense`, `ProfitBeforeTax` / `ProfitLossFromOrdinaryActivitiesBeforeTax`, `TaxExpense`,
`ProfitLossForPeriod` (then `ProfitLossForThePeriod`, `...FromOrdinaryActivitiesAfterTax`, ...),
`PaidUpValueOfEquityShareCapital`, `FaceValueOfEquityShareCapital`, `Basic/DilutedEarningsLossPerShare...`,
`OperatingProfitBeforeProvisionAndContingencies` (banks).

The Ind-AS instance has no operating-profit concept, so `operating_profit_cr` is **derived** as
`pbt + finance_costs - other_income` and `parse_note` says `operating_profit=derived(...)`. XBRL results carry no
shareholding, so `results_part2_shp` has rows only for HTML filings. The banking XBRL has no capital-adequacy concept
(`capital_adequacy_pct` NULL there).

## Store schema

Built by SSD Protocol A: fresh `<out>.tmp` (`journal_mode=OFF`, `synchronous=OFF`), rows sorted, `executemany` in
50,000-row batches, indexes after the load, `ANALYZE`, `journal_mode=DELETE`, atomic `os.replace`. Every data table has
`run_id` and `src_doc` / `src_row`; `check_source_columns` returns `[]` for each.

- `quarterly_results`: `symbol, isin, company_name, period_from, quarter_end, fy_label` (`FY2014`) `, fiscal_quarter` (`Q3`)
  `, consolidated, audited, bank_flag, ind_as_flag, published_at, published_date, timestamp_origin, fetched_at, seq_number,
  detail_format` (`html` / `xbrl` / `none`) `, detail_url, xbrl_url, revenue_cr, other_income_cr, total_income_cr,
  operating_profit_cr, depreciation_cr, ebitda_cr, finance_costs_cr, pbt_cr, tax_cr, pat_cr, paid_up_equity_cr, face_value,
  eps_basic, eps_diluted, gross_npa_pct, capital_adequacy_pct, roa_pct, npa_pct_ambiguous, parse_note, run_id, src_doc,
  src_row`. `src_doc` = the HTML or XBRL URL that was read; `src_row` = NSE `seqNumber`.
- `results_part2_shp`: `symbol, isin, quarter_end, consolidated, seq_number, published_at, published_date, public_pct,
  public_shares, promoter_non_encumbered_pct, promoter_non_encumbered_pct_of_promoter, promoter_pledged_pct_of_promoter,
  promoter_pledged_pct_of_total, promoter_pct_of_total, promoter_shares_pledged, promoter_shares_non_encumbered,
  timestamp_origin, fetched_at, run_id, src_doc, src_row`. `promoter_non_encumbered_pct` is % of total share capital.
- `dated_items`: the standard W4 table (`w4_store`), one summary row per filing: `source_name='nse_results'`,
  `doc_kind='quarterly_result'`, title, a one-line body (revenue, PBT, PAT, EPS), symbol / ISIN / sector tags,
  `extra_json`.
- `symbol_status`: resume ledger, one row per symbol (`ok` / `error`, filings listed / in range / skipped, detail ok / failed,
  error text).
- `build_run` (W1, `reality_engine.research.build_run.BuildRun`) and `w4_build_meta`: one row per run, prior runs carried over.
  A run interrupted before its final write keeps `finished_at` NULL.

## CLI

```
python -m reality_engine.ingestion.results_2010_fetcher \
    --start 2010-01-01 --end 2020-12-31 --out D:/RealityEngine/w4_sources/results_2010_2020.db \
    --universe active_nse --delay 0.25 --workers 1 --checkpoint-every 250
```

| Flag | Meaning |
|---|---|
| `--universe active_nse\|nifty500_fno\|all` | symbols from `master_companies` (read-only through `connect_ro`; never written) |
| `--symbols A,B` / `--limit N` | explicit symbols (override the universe) / first N only |
| `--master-db PATH` | master DB (default: the repo's `equity_intelligence.db`) |
| `--delay S` / `--workers N` / `--retries N` | polite delay after each request / parallel symbols with one session each / attempts per request |
| `--skip-detail` | list API only: no HTML / XBRL fetch, financial columns stay NULL |
| `--checkpoint-every N` | Protocol-A rebuild of the whole store after every N symbols (default 250) |
| `--resume` | reload `--out` read-only and skip symbols already `ok`; `error` symbols are retried; old rows keep their original `run_id` |
| `--overwrite` | needed to replace an existing `--out` without `--resume` (refused otherwise, exit 2) |

A checkpoint rewrites the whole store (never an in-place update): with a full ~5,900-symbol crawl, 250 symbols per
checkpoint is about 24 rewrites of a store of the order of 100-200 MB. Ctrl-C writes one last checkpoint; rerun with `--resume`.
A full crawl is about 5,900 symbols x ~40 filings x one detail request at `--delay 0.25`, so many hours; do not start it
without the owner's go-ahead.

## Known limits

- The HTML table has no column headers for the quarter: the first value column is taken as the current quarter, which is
  what the live pages show (one column). A page with several value columns would need a header check.
- `% of Gross/Net NPA` cannot be told apart as gross or net from the label, so it goes to `npa_pct_ambiguous`.
- Consolidated bank pages often print `0.00` for capital adequacy; it is stored as filed.
- Sector tags on `dated_items` come from `shp_2015_fetcher.load_sector_maps` (master DB, read-only).
- Registered in `reality_engine/scripts/data_inventory.py` (`DOCS`) for `D:/RealityEngine/w4_sources/*.db` scanning.
