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

## Forecaster ingestion (T-305): `forecaster_sources.py` -> 4 W4 groups

`reality_engine/research/forecaster_sources.py` reads the W4 stores as 4 more point-in-time source groups (total 12; the 8 T-280 groups are unchanged), tested by `reality_engine/tests/test_forecaster_sources.py` (31 tests, offline, SQLite fixtures written with `write_dated_store` under `tmp_path`; run `REALITY_DATA_ROOT='' python -m pytest -q reality_engine/tests/test_forecaster_sources.py`).

**Contract (every group).** `build_source_features(snapshot, base_panel, out_parquet=None, w4_root=_default_w4_root())`; CLI `--w4-root` (default `D:/RealityEngine/w4_sources`, `''`/`none` skips the W4 groups). `_default_w4_root()` is `None` when `REALITY_DATA_ROOT == ''` (offline pytest never touches D:), else `REALITY_W4_ROOT` or `D:/RealityEngine/w4_sources`. SQLite is opened only through `reality_engine.db.readonly.connect_ro`; a missing store or table leaves that group's columns **NaN** ("not available"), an existing store with no events gives 0 counts. Only `timestamp_origin = 'source'` rows are read. `published_at` goes through `_w4_known_at` (ISO8601 with `Z`, offsets, naive and minute-precision stamps; naive = UTC, so a date-only midnight is 05:30 IST) and `factor_weights.pit_sessions`: at or before 15:30 IST on a trading day -> same session, after 15:30 IST / weekend / holiday -> next session, past the last session -> dropped. Windows are `(date - days, date]` on that session date: 1m = 31d, 3m = 91d, 6m = 183d, 1y = 365d.

| Group | Source | Columns | Rule |
|---|---|---|---|
| `w4_news` | `news_dated.db` | `w4_news_count_1m/3m`, `w4_news_tone_1m/3m`, `w4_news_tone_chg_1m_3m` | `isins_json` -> entity (synthetic `INE_AUTO_*` and MF `INF*` drop out). Tone per item = `(pos - neg) / max(pos + neg, 1)` from word-boundary financial cue regexes over `title + body` (body is ~empty), window tone = mean, NaN with no items; change = 1m - 3m. The same headline from two outlets counts once per entity and session. |
| `w4_crisil` | `policy_dated.db`, `source_name='crisil_ratings'` | `w4_crisil_net_1y`, `_upgrade_1y`, `_downgrade_1y`, `_action_count_1y` | Upgrade / positive outlook = +1; downgrade / negative outlook / default / issuer not cooperating = -1 (down cues win); else 0. 1y sums, 0 when none. |
| `w4_reg_actions` | `rbi_dated.db`, `sebi_dated.db` | `w4_reg_rbi_count_3m`, `w4_reg_rbi_tone_3m`, `w4_reg_sebi_policy_count_6m`, `w4_reg_sebi_enf_sector_6m`, `w4_reg_sector_total_3m` | Per **panel sector**, 0 when none. RBI topic tags map to sectors (banking/slr_crr/nbfc/housing_finance/payments/gold_loan -> Financial Services; monetary_policy -> FS, Realty, Auto, Capital Goods, Construction, Consumer Durables; forex/fema -> IT, Healthcare, Oil Gas, Metals & Mining, Chemicals) plus non-generic explicit tags via `sector_match`; RBI tone = net of +1 easing/relief/framework titles and -1 penalty/ban/tightening titles (sum, not mean). SEBI circular/press_release/consultation_paper -> `policy_count_6m`, `order` -> `enf_sector_6m`; market topic tags (broker_exchange, mutual_funds, fpi, aif, ipo_offer, takeover_sast, insider_trading, lodr_disclosure) touch FS; an order tagged with exchange boilerplate (`Capital Markets`, `Exchange and Data Platform`) gets no FS tag and no company link, other orders add the linked company's sector. `total_3m` = all RBI + SEBI items touching the sector in 91d. |
| `w4_nsdl_fpi_sector` | `pib_nsdl_dated.db` (`nsdl_fpi_fortnight_flows` + `dated_items`) | `w4_nsdl_fpi_sec_net_1m/3m/6m`, `w4_nsdl_fpi_sec_auc_share` | All 62 NSDL `sector_name` values map to 22 canonical panel sectors (`NSDL_SECTOR_MAP`; `Sovereign`, `Others`, `Others4` skipped; `Total Financial Services` skipped when `Banks` is on the same report so FS is not double-counted). `net_*` = trailing sum of `net_equity_cr` / latest `auc_equity_cr` known at the date; `auc_share` = sector AUC / total mapped AUC of the latest report. NaN for unknown sector or no AUC. Availability = the `dated_items` `published_at` for that report (fallback `report_date T00:00:00Z`), so a Sunday 2024-03-31 report is unusable on 2024-03-28 and first usable on 2024-04-01. |

**Known W4 store defects handled in code (stores untouched).**
- `INE007A01025` (CRISIL Ltd) is tagged on ~21.6k CRISIL rating rows because the rating string says `Crisil B/Stable`. The tag is dropped unless `company_name` (`extra_json`, else the `title` prefix) starts with `crisil`; instead the rated company is recovered by `_norm_co(company_name)` (drops Ltd/Limited/Private/Pvt/LLP/India) matched uniquely against `shp_index.name` and `nse_master.name` (never for a Private/Pvt/LLP issuer, which is not the listed company of the same stem).
- `INE084A01016` (Bank of India) is tagged on news whenever the title says Reserve/State/Union/Central/Industrial Development Bank of India; the tag is dropped unless a `Bank of India` / `BANKINDIA` mention remains after stripping those.
- NSDL report 2023-02-28 (new taxonomy) is stored under `report_date = 2022-02-28`, next to the real 2022-02-28 report: the date in the URL (`FIIInvestSector_Feb282023.html`) wins over the stored label, and it uses the fallback `T00:00:00Z` stamp.

**Caveats.** Date-only W4 stamps (CRISIL, RBI, SEBI, NSDL) are midnight, so same-day items count from that session even if published after the close (they are not intraday-precise). Name matching and sector mapping are deterministic rules, not hand-checked per row. T-306 rebuilds `D:/RealityEngine/forecaster/` and the attribution with these 12 groups; nothing here writes there. Real-data verification numbers are in `docs/research/GROWTH_FORECASTER.md`.

## AR 2010-2020 Colab text store: `ar_colab_loader.py` -> `ar_2010_2020_text.db` (T-308)

`reality_engine/ingestion/ar_colab_loader.py` loads the Google Colab shards produced by `colab/ar_2010_2020_text.ipynb` (CPU, text layer) and `colab/ar_2010_2020_ocr.ipynb` (L4 GPU, scanned pages) — see `docs/COLAB.md` for the runbook, the worklist (`gdrive:InfoDiffusion_archive/colab/inputs/ar_2010_2020_worklist.parquet`, 36,365 pending reports prioritised liquid-universe-first), the polite-download/block stop rule, and the local 10-PDF hand-check. PDFs are held in memory only in Colab and never stored on Drive; only zlib-compressed page text travels. The loader rclone-copies `outputs/ar_text/` and `outputs/ar_ocr/` to a temp folder, builds a **new** store `D:/RealityEngine/w4_sources/ar_2010_2020_text.db` by SSD Protocol A (fresh `.tmp`, `journal_mode=OFF`, sorted insert, indexes after load, `ANALYZE`, `journal_mode=DELETE`, swap by `os.replace`; it refuses the live `reality_engine/data/` dir and `ar_2010_2020.db` itself), then deletes the temp shards. `--shards-dir PATH` loads a local folder instead; `--keep-shards` keeps the temp pull; `--limit-shards N` caps shards per source for pilots.

**Shard contract** (one row per page, sorted by `(doc_id, page)` inside each `shard_NNNNN.parquet` of 500 documents; the loader rejects unsorted shards): `doc_id` (`{scripcode}|{year}|{file_key}`, the T-303 `src_row`), `scripcode, year, file_key, isin, symbol, page` (1-based), `text_zlib` (zlib level 6 of the cleaned page text), `method` (`text_layer` or `ocr_<engine>`), `pdf_sha256, pdf_url, fetched_at` (UTC), `published_date, published_at` (BSE `dt_tm`), `notebook_version`. A page counts as usable text at >= 20 non-blank characters; sparser pages are queued for OCR by the text notebook instead of being written.

**`page_texts`** (one row per extracted page; unique `(doc_id, page)` after the load, indexes on `(isin, published_date)` and `method`): the shard columns plus `text_chars` (decompressed length) and the audit trio `run_id, src_doc` (PDF URL), `src_row` (doc id). A page arriving from both stages keeps the text-layer version (method rank: `text_layer` < `ocr_*` < other); duplicates dropped are counted in the build note. Read text with `zlib.decompress(text_zlib).decode("utf-8")`.

**`documents`** (one row per report with at least one extracted page; unique `doc_id`, index on `(isin, published_date)`): `scripcode, year, file_key, isin, symbol, pdf_url, pdf_sha256, published_date, published_at, first_fetched_at, last_fetched_at, pages, text_chars, full_text_sha256` (SHA-256 over pages in order, each page's UTF-8 bytes followed by a `\x0c` separator), `methods` and `notebook_versions` (comma-joined, first-seen order), plus `run_id, src_doc, src_row`. Reports whose every page is still unscanned-and-unextracted have no row here yet (they sit in the Colab OCR queue/manifests until the OCR run lands).

**`build_run`** (one row per loader build via `reality_engine/research/build_run.py`): `method`, `script_path`, git commit/dirty, started/finished, `reason` naming T-308 and the shard count, `input_files` (every shard pulled, with bytes/mtime), `bytes_written`, and `notes` with shards/pages/documents/duplicate/empty counts. Every `page_texts` and `documents` row carries that `run_id`. Expected full-run size is roughly 6-7 GB (about 150 KB compressed per report on T-303's measure); the CLI prints the new size and the combined queried-store total against the 300 GB cap. Tests: `reality_engine/tests/test_ar_colab_{worklist,loader}.py` (offline, `REALITY_DATA_ROOT=''`, tiny parquet/SQLite fixtures under `tmp_path`; run `python -m pytest -q reality_engine/tests/test_ar_colab_worklist.py reality_engine/tests/test_ar_colab_loader.py`).

## AR vLLM extraction store: `ar_extract_vllm.py` -> `ar_extract_vllm_2010_2020_<date>.db` (T-313)

`reality_engine/ingestion/ar_extract_vllm.py` loads the Colab vLLM extraction shards produced by `colab/ar_extract_vllm.ipynb` (A100; reader config preferred `Qwen/Qwen4-35B-A3B-FP8`, fallback `Qwen/Qwen3-32B-AWQ`; probe `colab/qwen4_probe.ipynb`) — see `docs/COLAB.md` for the model choice, the 40-document trial + 60-row grade gate **and RECALL check** that block bulk runs, and the unit estimate. Schema: `docs/AR_ATOM_CONTRACT.md`. Inputs are the T-308 page-text shards (`outputs/ar_text/`, `outputs/ar_ocr/`, optional `inputs/ar_text_seed/` whole-document page-0 export of the 2,740 T-303 texts). Shards are `shard_NNNNN.parquet` (rows) + `manifest_NNNNN.parquet` (per-document outcomes) under `outputs/ar_extract_trial/` (trial) or `outputs/ar_extract/` (bulk), 160 documents per pair, rows sorted by `(doc_id, page, measure, basis, period_kind, segment)`.

**Shard contract v2** (contract: `docs/AR_ATOM_CONTRACT.md`; one row per extracted printed value): the identity group (`doc_id` = T-303 `src_row`, `scripcode, year, file_key, isin, symbol, page`), the value group (`measure` on the v2 closed list of 86 codes — P&L, balance sheet, cash flow, per-share, banking, insurance, operating, segment, governance/audit, related-party — **or** `NEW:<words>` for a printed off-list fact — plus `printed_label, value` (float in the printed unit, parentheses negative), `value_text` (exactly as printed), `unit, scale, period, period_kind` (`current_year|previous_year|current_date|previous_date|not_stated`), `basis, basis_source, entity_scope, segment, is_total, value_kind, record_type`, and the v2 fields `statement` (`pnl|balance_sheet|cash_flow|notes|segment|mdna|directors_report|auditor_report|other`), `period_end_date` (ISO from the printed header, else `""` + `period_end_date_reason`), `fiscal_year_end` (`MM-DD`), `table_or_text`, script-computed `value_inr` (value × printed scale, INR only) and loader-stamped `restated` (`1` previous figure differs >0.5% from the earlier report, `0` matches, `""` no earlier report)), the evidence group (`snippet`, verbatim ≤280 chars from the cited page, gate-checked against that page's text before the row exists), extraction provenance (`model_name, model_version, prompt_version, prompt_fp` = `ar_vllm_extract:<12 hex>`, `reader, read_model, read_gateway=colab-vllm, read_harness`, `extracted_at`/`read_at`, `known_at`, `text_source`, shard `run_id` = the Colab extraction run, `status`, `status_reason`, `check_flags` for the soft arithmetic flags), and document context (`published_date, published_at, pdf_url, priority`). Reader model is config: preferred `Qwen/Qwen4-35B-A3B-FP8`, fallback `Qwen/Qwen3-32B-AWQ` (env `AR_EXTRACT_MODEL_ID`); a switch changes the fingerprint and voids the grade. Deterministic gates drop rows whose snippet is not verbatim, whose value text leaves the snippet, whose measure/statement/table_or_text/basis/unit/period_kind is off-list or missing (TEXT measures, name-only `major_raw_material` and `NEW:` facts excepted from the unit rule), or whose value does not parse; drops are counted per document in the manifest (`drop_reasons`). Arithmetic flags (`pbt_minus_tax_ne_pat`, `revenue_plus_other_ne_total_income`, `ebitda_recon_gap_soft`) are recorded in `check_flags`/`status_reason`, never used to correct a value.

**`extracted_rows`** (loader store; unique extraction keys after dedupe on `(doc_id, page, measure, basis, period_kind, segment, entity_scope, value_text)`, indexes on `(isin, measure, period_kind)`, `(doc_id, page)`, `(symbol, measure)`, `status`): the shard columns with the shard `run_id` renamed `extract_run_id`, plus the loader's own `run_id`, `src_doc` (PDF URL) and `src_row` (doc id). **Every row loads `status='unverified'`** (loader-forced): these are model reads, served only labelled, until independently matched against filed results/XBRL within 1% (row contract); the loader and notebook never promote a row.

**`doc_outcomes`** (from the manifest shards; unique `(doc_id, extract_run_id)`): per-document `outcome` (`ok|no_rows|no_candidate_pages|parse_error|model_error`), rows extracted/dropped + `drop_reasons`, pages total/selected, prompt/completion characters, arithmetic-flag count, extraction provenance, plus the loader `run_id/src_doc/src_row`.

**`atom_context`** (script-built by the loader, never the model; one row per `(isin, doc_id)`; `--atom-context`): PIT sector by ISIN (decision 8: `sector_own` first, BSE coarse columns separate, `company_industry` in the truth snapshot), close on/before `known_at` + previous trading day, market cap at `known_at` (empty until a shares lookup exists), 60-day ADV, index membership at `known_at` (empty for current-only sources — stamped honestly), days from fiscal year-end (`fiscal_year_end_date` from the doc's atoms) to publication + `filing_late_flag` (>180d), and `context_asof_max_date` (test-asserted ≤ `known_at`). The later-delisted flag lives in separate `delisted_after_known_at*` columns marked `uses_future=1` — exclude in backtests.

**`atoms` + `review_queue`** (two-reader matching, `--second-reader-dir`): both readers' raw rows stay in `extracted_rows` (dedupe keys include reader); `atoms` is the derived match on `(doc_id, page, measure, basis, period_kind, segment, entity_scope)` with `reader_count`, `readers_agree` (values within 0.5% and same unit), `agreement` (`agree|disagree|single`), both values/texts/units, and `confidence` (documented formula in `docs/AR_ATOM_CONTRACT.md`; model self-confidence stored separately, never driving the score). `review_queue` holds every disagreement with its reason.

**`build_run`** (one row per loader build): method naming T-313 and the shard count, `model` = the shard `MODEL_ID` (`Qwen/Qwen3-32B-AWQ`), `gateway` = `colab-vllm`, inputs, bytes written, notes with rows/duplicate/outcome counts. The loader builds a **new dated file** `ar_extract_vllm_2010_2020_<YYYY-MM-DD>.db` under `D:/RealityEngine/w4_sources/` by SSD Protocol A (fresh `.tmp`, `journal_mode=OFF`, sorted by `(isin, doc_id, page, measure, basis, period_kind, segment)`, 50,000-row batches, indexes after load, `ANALYZE`, `journal_mode=DELETE`, swap by `os.replace`; it refuses the live `reality_engine/data/` dir and the T-303/T-308 source store names). CLI: `python -m reality_engine.ingestion.ar_extract_vllm [--shards-dir DIR | --remote REMOTE] [--out PATH] [--limit-shards N] [--keep-shards] [--second-reader-dir DIR] [--atom-context --truth-snapshot PATH]`, and `--export-seed-shards DIR --seed-db PATH` for the T-303 seed export (page-0 whole-document shards, `method=seed_whole_doc`). Tests: `reality_engine/tests/test_ar_extract_vllm.py` (offline, mock model call, tiny synthetic pages, notebook-drift sentinels, v2 gates/context/two-reader/recall; run `REALITY_DATA_ROOT='' python -m pytest -q reality_engine/tests/test_ar_extract_vllm.py`).
