# Raw data families

Moved from `AGENTS.md` on 1 Nov 2026. What is actually on disk today: `tasks/DATA_INVENTORY.md`, which is generated.

`reality_engine/config.py` sets `RAW_ROOT` from `REALITY_RAW_ROOT` (default `D:\RealityEngine\raw`) and `raw_dir(source)` creates one folder per family. Raw files are the audit/replay copy (`AGENTS.md` rule 4), and `reality_engine/raw_store.py` content-addresses identical bytes. Since T-102 (Owner, 7 Nov 2026) the raw files live only on Google Drive and the local copies are deleted; every reader goes through `RawStore`, which downloads a file on demand (one `rclone copy --files-from` per company), md5-checks it and deletes it after use, so the folder table below describes what a family holds, not what sits on the MSI disk. `plugins/dsh-worker/jobs.yaml` schedules the daily fetchers. File counts are from `D:\RealityEngine\raw` on the MSI, 2 Nov 2026, unless dated otherwise. Folders not listed here: `tasks/DATA_INVENTORY.md`.

| Family | What it holds | Written / read by |
|---|---|---|
| `raw_market/` | Exchange API and bhavcopy dumps, one file per day/month/window: NSE CM/full bhavcopy + delivery, BSE bhavcopy + deliverables, index closes, participant OI/volume, FII derivative stats, SME, PIT/SAST/corporate-action/bulk-block-short/results-XBRL JSON and CSV, plus `mc_fiidii/`; 29 subfolders. | `fetch_market_raw.py`, `fetch_nse_api_raw.py`, `load_market_raw.py`; daily jobs in `jobs.yaml`. T-236 (22 Nov 2026) backfilled 2010-01..2018-12 (NSE/BSE bhavcopy + delivery, bulk/block/short, PIT from 2015-11, SAST, corporate actions, FII/DII, NSDL, indices); 2010-11 NSE bhavcopy has no ISIN/TOTALTRADES, the loader reads both as optional. |
| `bhavcopy/` | Legacy NSE/BSE bhavcopy backups (`BHAVCOPY_DIR`), 34 files: `sec_bhavdata_full_DDMMYYYY.csv`, `ind_close_all_DDMMYYYY.csv`, `BhavCopy_BSE_DDMMYYYY.csv`, kept for replay/audit and the historical backfill. | Written by `ingestion/nse_client.py` and `ingestion/bse_client.py`; read by `pipeline/data_audit.py` and the backfill path. |
| `fo_bhavcopy/` | Daily NSE F&O bhavcopy: one row per contract with OHLC, open interest and its change, volume and settlement, 2019 onwards. | `fetch_fo_bhavcopy.py`; 3,861 files; parsed into `market_state_b.fno_oi_daily`. |
| `index_constituents/` | Current index-member CSVs from niftyindices.com: exactly three `*_current.csv` files (Nifty 50, Nifty 100, Midcap 150) on 30 Oct. Current members only, no history, so a backtest on it has survivorship bias. | `load_index_membership.py`. |
| `index_history/` | Dated Nifty constituent-change notices (PDFs from 2019, 454 files in all) plus current-member anchor CSVs, used to rebuild valid_from/valid_to intervals. | `fetch_index_history.py`. |
| `price_bands/` | One NSE `sec_list_DDMMYYYY.csv` per session: symbol/series, circuit band (2/5/10/20/40% or No Band) and GSM remarks; the band-hit itself is derived later from OHLC. | `fetch_price_bands.py`; 1,685 files, loaded into `price_bands`. |
| `raw_market/nsdl_fpi_daily/`, `raw_market/nsdl_fpi_fortnight/` | Daily FPI flows by route, and fortnightly sector-wise FPI holdings (AUC) plus net flows as static HTML per fortnight. `fetch_nsdl_raw.py` can also write `nsdl_reports/` and `nsdl_limits/`; neither is on D. | `fetch_nsdl_raw.py`; only `nsdl_fpi_daily` is a daily `jobs.yaml` job. |
| `tax_sources/` | Enacted Finance Act / Gazette PDFs. Every `tax_rule` row carries the source URL, page and a verbatim quote; missing years are listed by `--check`. | `build_tax_rules.py`. |
| `input_cost_series/`, `commodity_series/` | Commodity prices, WPI item series, IMD rainfall and news price points behind the factor spine/input-cost work (CSV/JSON, dated). | `fetch_commodity_series.py`, `fetch_wpi_items.py`, `fetch_imd_rainfall.py`, `extract_news_prices.py`. |
| `user_research/`, `user_research_drive/` | Drive research material — broker reports, user spreadsheets/docs, videos, downloaded zips and the extracted tree. No registry points at it; 2,906 + 236 files, after duplicates were deleted on 2 Nov. | Manual/rclone; `tasks/archive/optimizations/HANDOFF_2026-10-26.md` records the extraction. |
| `decks_full/` | Investor-presentation PDFs, content-addressed as `<sha[:2]>/<sha>.pdf`; BSE filings plus NSE-only decks. 23,324 files, 116 GB. On Perfect_Machine this folder is empty (22 Dec 2026): raw decks are on the SV Google Drive at `gdrive:InfoDiffusion_archive/decks/{bse,nse}` (23,596 files), `.../msi_raw/raw/decks` (421) and, in a second folder of the same name seen only through `gdrive_ro:` (id `1aSQEfkMMGmpEpDDq7tI9MH7kmNJNemTH`), `InfoDiffusion_to_upload/decks` (2,064). None of the 2020 filings matched. | `fetch_decks.py`; `load_deck_chunks.py`; raw NSE announcement JSON in `raw_market/nse_announcements/`. |
| `results_pdfs/` | Quarterly-results PDFs, `<quarter_end>/<sha256>.pdf`. 158 files on D; the rest are on Drive (14,169 there on 27 Oct). | `results_notes.py`; Drive copy at `gdrive:InfoDiffusion_archive/results_pdfs`. |
| `concall_pdfs/` | Concall transcript PDFs, content-addressed as `<sha[:2]>/<sha256>.pdf`, with `_manifest.jsonl` (corporate_documents id, ISIN, sha, known_at). 11,101 files; the sibling `concall_pdfs_probe/` holds 773 probe downloads. | `concall_refetch.py`. |
| `material_announcement/` | Material-announcement PDFs under `<kind>/<symbol>/<key>.pdf`, downloaded from the original URL by the same generic downloader as decks/ARs/RBI. 6,621 files. | `fetch_originals.py`. |
| `nse_announcements/` | Raw NSE corporate-announcement JSONL per run and symbol (subject, description, exchange dissemination time, attachment URL, bucket), plus downloaded attachments. Used to find NSE-only decks and transcripts. 19,593 files. | `nse_announcements.py`. `fetch_decks.py` reads `raw_market/nse_announcements/`, which is not on D. |
| `raw_market/masters/` | Exchange scrip masters: BSE `bse_scrips_<segment>_<status>.json` (Equity, MT, SME; active, delisted, suspended) and NSE `nse_EQUITY_L.csv` / `nse_SME_EQUITY_L.csv`. 11 files. | `build_security_master.py` (also read by `build_truth_snapshot.py`, `fetch_nse_industry.py`). |
| `transcripts_raw/` | Call transcripts reached through a link in a filed cover letter, content-addressed `<sha[:2]>/<sha>.pdf`, with `_dedupe/sha_index.db`. 16 PDFs (9 Nov). | `reality_engine/pilot3/linked_transcripts.py` (T-157). |
| `raw_market/amfi_nav/` | AMFI NAV history, one gzipped file per calendar month (`YYYY-MM.txt.gz`, all schemes); NAV of day d is known at the end of d, never before. | `fetch_etf_nav.py`; builds `fund_nav`, `etf_premium`, `etf_inav`. |
| `ar_queue/` | Annual-report ingestion queue and state: vocabulary, placeholder-ISIN map, wrong-company scan outputs and temporary text. | `ar_queue.py`, `ingest_annual_reports.py`. |
| `macro_pdfs/` | RBI, Union and state budget, and Economic Survey PDFs. Not on D: `gdrive:InfoDiffusion_archive/macro_pdfs` (493 files on 27 Oct). `rbi/` on D holds 106 files. | `ingestion/macro_pdf_fetcher.py`; `MACRO_PDFS_DIR`. |
| `pilot60_history/` | BSE 2019-01-01..2024-03-31 document history for the pilot-60: `<symbol>/<bucket>/<newsid>.pdf` with a CSV and a SQLite manifest. | `fetch_pilot60_history.py`. |
| `nse_shp_xbrl_pilot/` | Raw shareholding XBRL for the pilot: 563 gzipped filings downloaded from 566 indexed (3 fetch 404s), parsed into `shp_xbrl_pilot.db` and copied into the core v4 store. | `fetch_shp_xbrl_pilot.py` (`--universe <isin,symbol csv>` fetches a new company set into the same folder, e.g. u8/q12/p20 on 9 Nov; the pilot3 build reads this folder for `shp_holder` and `shp_pledge`); `tasks/arch_v4/SHP_XBRL_PILOT_REPORT_2026-10-31.md`. |
| `nse_shp_xbrl_universe/` | Every NSE shareholding XBRL filed since 2024-04-01 for the universe store (T-209): 27,307 gzipped filings, 0.28 GB, flat `<file>.xml.gz`; 53 indexed filings unavailable (27 NSE 404s, 26 placeholder `.../-` links) and one file corrupt at source. | `reality_engine/structured/universe_build.py --fetch` (resumable, pool sessions ~6 req/s, self-stops on a sustained >5 % error rate); parsed into `D:/RealityEngine/structured/structured_universe.db`. |
| `kec_transcripts/` | KEC call transcripts from kecrpg.com, 45 files, with `_known_at.json` taken from each filed cover letter. | `tasks/pilot60/proto3_text/kec_fetch.py`. |
| `reddit/` | Reddit question-mining dumps used to build the question bank. | `fetch_reddit_questions.py`. |
| `D:\RealityEngine\pdfs` (outside `raw/`) | Legacy annual-report PDF pile, 5,364 files, reused rather than duplicated under `raw/pdfs`. | `PDFS_DIR` in `reality_engine/config.py`; `ingest_annual_reports.py`. |
| `raw_market/masters/` | Exchange security masters: BSE scrip lists (Equity, MT, SME; active, delisted, suspended) as JSON and NSE `EQUITY_L.csv` / `SME_EQUITY_L.csv`, fetched 8 Oct 2026; the source for listing status and symbol/ISIN lists. | security-master loaders (see `grep -r nse_EQUITY_L reality_engine`). |
| `transcripts_raw/` | Call transcripts fetched from the links printed in one-page transcript cover letters (T-157, 9 Nov), stored by sha256 prefix folder with `sha_index.db` and a `_dedupe` folder. | `reality_engine/pilot3/linked_transcripts.py`. |
| `linked_docs/` | Documents fetched by the filing-register link follower (Wolf, 18 Nov): `<SYMBOL>/<EXCHANGE>_<FILING_ID>_<sha>.pdf`, indexed in `sha_index.db`; a held file sets the filing's status to `link_held`. | `reality_engine/pilot3/filings.py` (link follower). |

**Refill, 26 Dec 2026.** `equity_intelligence.db` had lost `price_bands` and `circuit_hits` for 2022-02-19 to 2026-09-14 (a restore rolled them back). They were read again from NSE's own files on Drive: `price_bands` 1,281,394 to 4,207,159 rows (1,124 sessions), `circuit_hits` 259,992 to 494,062 (1,122 sessions). All 801 held `circuit_hits` days came out identical. The table keeps one row per symbol, series and day: a share that touched both bands on one day shows only the last one in NSE's file (18,566 such days in the refill). `circuit_hits` has no rows on 2023-04-24, 2023-11-12, 2023-12-18, 2024-03-02, 2024-08-12, 2025-02-01, 2026-01-12 and 2026-02-01; `price_bands` none on 2022-05-10, 2022-07-12, 2023-11-12, 2024-03-02, 2025-02-01 and 2026-02-01: treat those days as unknown, not as no hit. Undo: delete the days in `D:/RealityEngine/experiments/bands_refill_20261226/new_days.json`.

## Annual reports: side database (which document is the report and which ISINs belong together)

`python -m reality_engine.scripts.ar_side` (`reality_engine/scripts/ar_side.py`) rebuilds `D:\RealityEngine\controller\command\ar_side\ar_side_v2.db`
from `ar_facts.db`, `equity_intelligence.db` and the newest truth snapshot, all read only (3-4 minutes).
**At merge, `ar_side_v2.db` must be put in place** at `D:\RealityEngine\controller\command\ar_side\ar_side_v2.db` (or set `REALITY_AR_SIDE`).

| Table | One row per | Holds |
|---|---|---|
| `document` | `ar_docs` row | kind (`annual_report`, `notice_only`, `press_release`, `extract`, `unknown`) and the reason, from page count and fact text; the exchange's category is not used |
| `company_year` | report document, or company-year still to read | which report counts and from when to when (`valid_from`, `valid_to`), why the others do not; `read_order` for the unread (traded value 10 crore+ FY26, FY25; 1-10 crore; rest) |
| `isin_rekey` | distinct `old_isin` -> `new_isin` pair from `isin_rekey_log` | used by `ar_check` to follow old and renamed ISINs in both directions |

The old `polarity` (`denied`/`affirmed`/`unclear`) table and word rules were removed from both `ar_side.py` and the read path (`ar_check.py`, `facts.py`, `evidence.py`).
Lookup side: `skip_doc` and `report_for(isin, fiscal_year, as_of)` (tie-broken by `doc_id DESC`) in `ar_side.py`, called
by the two live planners through `reality_engine/query/ar_check.py` (tests `reality_engine/tests/test_ar_check.py`, `reality_engine/tests/test_ar_side.py`):

- FACTS (`reality_engine/query/planners/facts.py`) and the annual-report quotes of EVIDENCE
  (`reality_engine/query/planners/evidence.py`) read one counting report per company-year, by `doc_id`. A report
  filed after `as_of` never counts, so the earlier filing does. Old and renamed ISINs are followed both ways
  through `isin_rekey` (and `equity_intelligence.isin_rekey_log`). No year asked: the newest counting report known
  at `as_of`, and the answer names its year. A year with only an `unknown` document held (filed on or before
  `as_of`) says "a document is held ... but could not be confirmed as the annual report" and names it. A quarter
  or month window in EVIDENCE reads the counting reports of all years, then applies the window. A document named
  by date is read as named, unless it is not a report or belongs to another company (checked by both `ar_doc_identity`
  and `document.isin`); every skipped named document records why it was skipped.
- Yes/no style annual-report facts (a label without a value, or `value_raw` Yes/No/Nil/Not applicable) never say
  denied, affirmed or "NOT so". They print `topic: <label> | "<FULL quote>" (doc <id>, p<page>)` with one line once
  per reply: `"a label is only a topic; the quote decides whether it is so"`. A bare label with no quote is omitted
  and counted in the reply. Any row whose quote holds a negating or exempting word (`not`, `no`, `nil`, `none`,
  `neither`, `never`, `without`, `except`, `other than`, `exempt`, `un-`/`non-` forms, `n't`) carries
  `quote_has_negation: true`, computed at read time as a hint to read (never a verdict).
- Passage reranking (`reality_engine/query/rerank.py`) counts non-overlapping metric terms (so `"auditor"` cannot
  count twice as `"audit"` and `"auditor"`) and matches terms with `&`, `-`, `/`, spaces or length `<= 2`
  (`r&d`, `debt-equity`, `p/e`, `pe`, `ev/ebitda`, `non-performing`, `roe`) with alphanumeric boundaries rather than
  inside other words. Short-document BM25 length flooring was removed.
- `ar_check.side_db` never opens `ar_facts.db` and never requires `polarity`. If the side database is older than
  `ar_facts.db` (by mtime/WAL), it notes that it is older and still serves ISIN chains and company-year records.
  If the side database is missing or unreadable, the lookup answers as before and adds "annual report check not
  available". Path: `REALITY_AR_SIDE`, else `ar_side_v2.db` (or `ar_side.db` in fixtures) in the data root, else
  `ar_side.OUT` (`ar_side_v2.db`) when the data root is the default one.
- Not covered: annual-report text read from `document_chunks` or the chunk pilot store is not filtered, and
  `reality_engine/pilot3/stores.py` still takes annual lines from every `ar_facts` document.

Limits: most reports have no page text, so kinds rest on extracted facts; subsidiaries'
reports are not detected; a later filing is taken as the revised one without comparing text; December
year-end companies can carry two years' reports under one fiscal label.

## Annual reports: settled units (side database)

`python -B -m reality_engine.scripts.ar_units count` then `settle` (`reality_engine/scripts/ar_units.py`)
writes `D:\RealityEngine\controller\command\ar_side\ar_units_v1.db` from `ar_facts.db` and
`results_xbrl.db`, both read only (resumable; rerun after new reports are read). Tables: `doc_unit`
(unit strings per report) and `unit` (per report, page, unit, kind, figure: the settled scale, its
state and evidence). It records what a misread rupee sign or a two-scale figure most likely means;
`ar_facts.db` is never changed. Rules and use: `docs/AR_ASK.md`, "Units".

## Pre-inference empty-input guard (25 Dec 2026)

`reality_engine/scripts/ar_queue.py` (`read_piece`, `read_piece_kilo`, `read_piece_gemini`, `drive`) and
`reality_engine/scripts/ingest_annual_reports.py` (`call`, `worker`) validate the prompt body after `TEXT:` with
`reality_engine/reader_input_guard.py`. Empty, whitespace-only, or marker-only pieces are refused before any model call
and recorded as `"no text on the page"` (`.skip.txt` in `ar_queue.py`; non-`ok` error row in `ar_pieces`), never
counted as read. Pages containing only a number or short table remain eligible. Tests:
`reality_engine/tests/test_reader_input_guard.py`.
