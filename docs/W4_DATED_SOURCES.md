# W4 dated-source stores (T-283)

W4 fetchers (news, filings, macro and other dated web sources) land their output in small per-family SQLite stores under `D:/RealityEngine/w4_sources/` (`W4_ROOT` in [`reality_engine/ingestion/w4_store.py`](../reality_engine/ingestion/w4_store.py)). One shared builder writes every store so the schema, the point-in-time contract and the SSD write pattern stay identical across families. The stores are listed in `tasks/DATA_INVENTORY.md` like `pilot3/<filename>`: `reality_engine/scripts/data_inventory.py` globs `D:/RealityEngine/w4_sources/*.db` and labels those databases `w4_sources/<filename>`.

## Builder: `reality_engine/ingestion/w4_store.py`

```python
from reality_engine.ingestion.w4_store import write_dated_store, merge_into_store, W4_ROOT

write_dated_store(
    W4_ROOT / "news.db", items,                      # dicts or DatedItem
    run_id="w4-news-2026-12-09-a",
    script_path="reality_engine/ingestion/news_feed_client.py",
    notes="first build",
    extra_tables=None,                              # optional side tables, see below
)

merge_into_store(W4_ROOT / "news.db", new_items,    # add to an existing store
                 run_id="w4-news-2026-12-10-a", script_path="...", notes="daily top-up")
```

Both functions return the store `Path`. `merge_into_store` on a missing file is exactly `write_dated_store`.

### W1 audit trail: `build_run` + `run_id`/`src_doc`/`src_row` (T-299)

Every W4 store carries W1's exact audit trail (`reality_engine/research/build_run.py`): a `build_run` table (one row per batch, written via `BuildRun.start`/`write`/`finish` before `journal_mode=DELETE`) alongside the legacy `w4_build_meta`, and provenance columns on every data row. `merge_into_store` reloads the existing `build_run` rows read-only and preserves them, so batch history accumulates across merges instead of keeping only the latest build.

- `dated_items.run_id` — the build batch that wrote the row. New rows take the current build's `run_id`; a row reloaded during a merge keeps its original `run_id`.
- `dated_items.src_doc` — the source document (the item `url` unless the fetcher supplied one).
- `dated_items.src_row` — the source row (`<source_name>:<content_hash[:16]>` unless supplied).

`check_source_columns` on `dated_items` returns `[]` (all three columns present and non-empty on every row). The standalone RBI builder (`rbi_archive_fetcher.write_dated_db`) writes the same columns and `build_run` table next to its key/value `w4_build_meta`, handling legacy stores that lack the columns or the table. The PIB/NSDL side tables (`nsdl_fpi_fortnight_flows`, `nsdl_fpi_daily_flows`) carry `run_id`/`src_doc`/`src_row` too (fortnight: `src_doc` = report `url`, `src_row` = `<report_date>|<sector_name>`; daily: `src_doc` = `url`, `src_row` = `<trade_date>|<asset_class>|<route>`), stamped in `write_pib_nsdl_store` with existing values preserved on merge and prior `build_run` rows passed through `write_dated_store`.

### SSD Protocol A (mandatory, `docs/SSD_WRITE_PROTOCOL.md` A)

Every build, including merges:

1. Writes a fresh `<db>.tmp` file (stale `.tmp` sidecars deleted first) with `PRAGMA journal_mode=OFF; synchronous=OFF; temp_store=MEMORY; cache_size=-500000;`.
2. Sorts rows by `(published_date, source_name, content_hash)` and deduplicates on `(source_name, url, content_hash)` (first occurrence wins).
3. Bulk-inserts with `executemany` in 50,000-row batches, one `commit()` per batch.
4. Creates indexes only after the load, then `ANALYZE`.
5. Switches `PRAGMA journal_mode=DELETE`, closes, and atomically replaces the target with `os.replace`. A failed build deletes the temp file and leaves the previous store untouched.

Merges never patch the live file in place: existing rows are read back through `reality_engine.db.readonly.connect_ro`, combined with the new items, and rebuilt cleanly by the same protocol. There is no compaction pass and no copying of store files anywhere in the builder; `python -m reality_engine.scripts.ssd_write_lint reality_engine/ingestion/w4_store.py` reports 0 findings.

### Item normalisation

`_normalize_item` accepts a dict or a `DatedItem` and fills the gaps deterministically: `published_date` is derived from `published_at` with `ensure_iso_date` (source-local date, offsets never shift the day); `content_hash` defaults to the SHA-256 of `title + "\n" + body` (`sha256_text`); `fetched_at` defaults to `utc_now_iso()`; tag lists may be given as lists or JSON strings under `symbols`/`isins`/`sectors` or `symbols_json`/`isins_json`/`sectors_json` and are stored sorted and deduplicated. An item with no parseable date, no `source_name`/`doc_kind`/`url`, or a `timestamp_origin` other than `source`/`fetch` raises `ValueError` instead of writing an undeduplicable row.

`extra_tables` maps a table name to `{"ddl": "CREATE TABLE ...", "rows": [dict, ...]}` for small family side tables (for example a fetch log). Table and column names must be plain identifiers; the DDL must create the table. Side-table rows load in the same batches-before-indexes order as `dated_items`.

## Schema: `dated_items`

| Column | Type | Meaning |
|---|---|---|
| `item_id` | INTEGER PK AUTOINCREMENT | Store-local id, assigned in sorted order at build time |
| `source_name` | TEXT NOT NULL | Fetcher/outlet key, part of the dedupe key |
| `doc_kind` | TEXT NOT NULL | Kind of document (`article`, `filing_pdf`, ...) |
| `published_at` | TEXT NOT NULL | Publication timestamp as stored by the fetcher (see PIT contract) |
| `published_date` | TEXT NOT NULL | `YYYY-MM-DD` publication date (source-local) |
| `timestamp_origin` | TEXT NOT NULL | `source` or `fetch` — see PIT contract |
| `fetched_at` | TEXT NOT NULL | When we fetched the item (UTC ISO) |
| `url` | TEXT NOT NULL | Canonical item URL, part of the dedupe key |
| `pdf_url` | TEXT | PDF URL when the item has one |
| `title` | TEXT NOT NULL | Item title |
| `body` | TEXT | Extracted text, when available |
| `content_hash` | TEXT NOT NULL | SHA-256 of the content, part of the dedupe key |
| `symbols_json` | TEXT NOT NULL | JSON list of ticker symbols (possibly empty) |
| `isins_json` | TEXT NOT NULL | JSON list of ISINs (possibly empty) |
| `sectors_json` | TEXT NOT NULL | JSON list of sector/industry labels (possibly empty) |
| `extra_json` | TEXT | Family-specific extras as JSON, when supplied |
| `run_id` | TEXT NOT NULL | W1 audit: build batch that wrote the row (original batch kept on merge) |
| `src_doc` | TEXT NOT NULL | W1 audit: source document (item `url` by default) |
| `src_row` | TEXT NOT NULL | W1 audit: source row (`<source_name>:<content_hash[:16]>` by default) |

Indexes, created after the load: `ux_dated_items_hash_url` (unique, on `source_name, url, content_hash`), `idx_dated_items_pubdate` (on `published_date, source_name, content_hash`), `idx_dated_items_origin` (on `timestamp_origin, published_at`).

## Schema: `build_run` (W1 audit trail)

One row per build batch (W1 `build_run` DDL — merges preserve prior rows, so history accumulates): `run_id` (PK), `method`, `script_path`, `git_commit`, `git_dirty`, `model`, `gateway`, `harness`, `started_at`, `finished_at`, `reason`, `input_files` (JSON), `bytes_written`, `notes`. Written by `BuildRun.start`/`write` at build start and `finish` (with `bytes_written`) before the journal-mode switch. `w4_build_meta` below is kept unchanged for existing readers.

## Schema: `w4_build_meta`

One row per build (a merge rebuild writes exactly one new row describing the combined store): `meta_id` (PK), `run_id`, `script_path`, `built_at` (UTC ISO), `notes`, `row_count` (rows in `dated_items` after the build). The table is the audit trail for stores: every rebuild records who built it, with which script, and how many rows resulted.

## Point-in-time contract: `timestamp_origin`

The same store serves two very different readers, and `timestamp_origin` is what keeps them apart:

- **`source`** — `published_at` is the publisher-stated publication time (RSS `pubDate`, filing timestamp, article metadata). This is the only origin a 2021-2025 backtest may use at face value: filter on `published_date` / `published_at` and the row was genuinely knowable then.
- **`fetch`** — `published_at` is when we fetched the item because the source stated no time. The row was not knowable at `published_at`; treating it as published then leaks future information into a backtest. `fetch` rows are for live-forward use, and in any historical query they may only be used from `fetched_at` onward (`fetched_at <= as-of date`).

Rule of thumb: backtests query `timestamp_origin = 'source'` (plus any `fetch` rows gated on `fetched_at`); live runs use everything already fetched. When a fetcher cannot date an item from the source itself it must say `fetch` — guessing a source date is worse than admitting fetch time.

## Tagger: `CompanySectorTagger`

`CompanySectorTagger.from_db()` loads `(isin, nse_symbol, bse_code, company_name, sector, industry)` from `master_companies` plus `(isin, symbol, sector, industry, basic_industry)` from `company_industry` through `connect_ro` (an optional `db_path` overrides the master DB; a missing or unreadable DB yields an empty tagger, never an exception). `CompanySectorTagger.from_rows(rows)` builds the same index from row dicts with no database, for tests and fixtures.

`tag(text)` returns `(symbols, isins, sectors)`, each sorted and deterministic: uppercase ticker tokens, ISINs, BSE codes and cleaned company names match on word boundaries using an O(1) anchor-word prefilter over `body`'s lowercase tokens (the `news_feed_client.tag_symbols` pattern), sector/industry/basic-industry labels match as words (case-insensitively at 4+ characters; under 3 characters never), and a company hit also contributes all of its labels. Symbols are capped at 12 (`MAX_TAG_SYMBOLS`); ISINs and sectors are not capped. Empty text or an empty index returns three empty lists.

## Inventory

`reality_engine/scripts/data_inventory.py` scans `D:/RealityEngine/w4_sources/*.db` alongside the data folder and `pilot3`, labelling W4 stores `w4_sources/<filename>` in `tasks/DATA_INVENTORY.md`. Run it as usual (`python -m reality_engine.scripts.data_inventory`) whenever stores are added; check the inventory before declaring any dated source absent.

## SEBI dated archive: `sebi_archive_fetcher.py` -> `sebi_dated.db`

`reality_engine/ingestion/sebi_archive_fetcher.py` (T-285) builds `D:/RealityEngine/w4_sources/sebi_dated.db` (`source_name="sebi"`, `timestamp_origin="source"`) through `write_dated_store` / `merge_into_store` above — no store boilerplate of its own. Categories (`--kinds`, default all): `circulars` -> `circular`, `press_releases` -> `press_release`, `orders` -> `order`, `consultation_papers` -> `consultation_paper`. It GETs each listing page for the `JSESSIONID` cookie, then POSTs `sebiweb/ajax/home/getnewslistinfo.jsp` (`next="s"` first page, `next="n"` after; `DD-MM-YYYY` dates, chunked by year, paged by `totalpage`), fetches detail pages for the `sebi_data/attachdocs/...pdf` URL and a body capped at 15,000 chars, and tags items with `CompanySectorTagger.from_db()` plus SEBI regulatory keywords (`insider_trading`, `ipo_offer`, `mutual_funds`, `fpi`, `lodr_disclosure`, `takeover_sast`, `aif`, `broker_exchange`, `enforcement_order`). Each row's `content_hash` is `sha256_text("sebi|<doc_kind>|<url>|<title>|<published_date>")`, so detail enrichment never duplicates a listing row. `--rss-only` reads the live `sebirss.xml` feed instead; `--no-detail` stops at listing rows.

```bash
python -m reality_engine.ingestion.sebi_archive_fetcher --start 2021-01-01 --end 2026-12-09 --out D:/RealityEngine/w4_sources/sebi_dated.db
```

## Policy family: `policy_archive_fetcher.py` -> `policy_dated.db`

`reality_engine/ingestion/policy_archive_fetcher.py` (T-287) builds `policy_dated.db` (2021-2026 by default) through `write_dated_store` / `merge_into_store`, all rows `timestamp_origin="source"`:

- **DGFT** (`source_name="dgft"`, kinds `notification` / `public_notice` / `trade_notice`): the `CP/?opt=...` HTML tables; `DD/MM/YYYY` dates, PDF attachment URL as `url`/`pdf_url`, `extra_json={"number", "fy"}`.
- **CCI** (`source_name="cci"`, kind `antitrust_order`): CSRF token from the orders page, then the paginated `POST /antitrust/orders/list` JSON; `file_content` unescaped to the order PDF URL, `extra_json={"case_no", "order_type", "main_order_date"}`.
- **CRISIL** (`source_name="crisil_ratings"`, kind `rating_action`): `rating_sme_listing_service.json?cmd=RR&start=<offset>&limit=<end_offset>` — `limit` is an end offset, not a page size (page 2 is `start=100&limit=200`); newest-first with `--max-crisil-items` (default 5000) and stop-before-start-date. `ratingDate` is `%b %d, %Y`, doc URL is the RatingDocs HTML page, `extra_json={"company_name", "company_code", "industry_name", "pr_id"}`.

Every item is tagged with `CompanySectorTagger.from_db()` (graceful empty fallback) plus keyword sectors (`import_export_policy`, `anti_dumping_mip`, `antitrust_competition`, `credit_upgrade`, `credit_downgrade`, `credit_reaffirmed`). CLI: `python -m reality_engine.ingestion.policy_archive_fetcher --start 2021-01-01 --end 2026-12-09 --out D:/RealityEngine/w4_sources/policy_dated.db [--sources dgft,cci,crisil] [--max-crisil-items 5000] [--delay 0.3]`.

## Tests

- `reality_engine/tests/test_w4_store.py` (run with pytest, stores only under `tmp_path`): Protocol-A build shape (journal mode, indexes, meta row, dedupe, sort order), merge preserving old rows without duplicates, extra tables, tagger hits for tickers/names/ISINs/sectors and the 12-symbol cap, the W1 `build_run`/`run_id`/`src_doc`/`src_row` audit trail (including merge history and original-run-id preservation), and an `ssd_write_lint` regression asserting 0 findings on `w4_store.py` and `data_inventory.py`.
- `reality_engine/tests/test_w4_sebi.py`: SEBI listing/detail/RSS parsing (all `href` quoting styles, `totalpage`), `s`->`n` pagination with injected HTTP, a `w4_store` write/merge round-trip under `tmp_path`, and an `ssd_write_lint` regression on `sebi_archive_fetcher.py`.
- `reality_engine/tests/test_w4_policy.py` (T-287, zero network): DGFT table parsing (all three kinds, `DD/MM/YYYY`, PDF URLs), CCI CSRF extraction + POST pagination + `file_content` URL resolution, and CRISIL end-offset pagination (`start`/`limit`) with stop-before-start and credit upgrade/downgrade tagging, plus a `write_dated_store` + `merge_into_store` round-trip and the 0-finding `ssd_write_lint` check on `policy_archive_fetcher.py`.
