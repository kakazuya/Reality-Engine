# Colab runs

How-to for the Google Colab compute-unit runs (OBJECTIVE section 9, units
expire 13 Dec 2026). Shivam presses **Run all** under the Neo account; every
notebook is resumable and holds no secrets (the repo is public).

## AR 2010-2020 annual-report text + OCR (T-308, W8 item 2)

Code (laptop): `reality_engine/ingestion/ar_colab_loader.py`. Tests:
`reality_engine/tests/test_ar_colab_loader.py`,
`reality_engine/tests/test_ar_colab_worklist.py` (offline, tiny fixtures).
Notebooks: `colab/ar_2010_2020_text.ipynb` (CPU runtime) and
`colab/ar_2010_2020_ocr.ipynb` (L4 GPU runtime), also copied to
`gdrive:InfoDiffusion_archive/colab/`.

### What runs, in order

1. **Worklist (already exported).**
   `gdrive:InfoDiffusion_archive/colab/inputs/ar_2010_2020_worklist.parquet`
   — 36,365 reports: every `ar_index` row of `D:/RealityEngine/w4_sources/ar_2010_2020.db`
   not already `ok` in `ar_texts` (39,105 pointers, 2,740 read by T-303).
   Priority order: 0 = strategy-liquid universe (Nifty500 or F&O per the T-303
   join; 790 reports), 1 = other mapped companies with an ISIN (29,590),
   2 = unmapped (5,985); dated before undated, then by publication date.
   Columns: `doc_id` (`scripcode|year|file_key`, the T-303 `src_row`),
   `scripcode, year, file_key, pdf_url, isin, symbol, company_name,
   published_date, published_at` (BSE `dt_tm`), `is_nifty500, is_fno_eligible,
   strategy_universe, priority, seed_status, downloadable`. `seed_status`
   carries T-303 knowledge: 43 `no_text` (scanned) go straight to the OCR
   queue; `fetch_error` rows (6) are retried.
   Regenerate any time with
   `python -m reality_engine.ingestion.ar_colab_loader --export-worklist PATH --upload-worklist`
   (reads `ar_2010_2020.db` read-only via `connect_ro`).
2. **Text notebook (CPU).** Mounts Drive, downloads each PDF **into memory
   only** (never written to disk or Drive, so no PDFs ever sit on Drive),
   at most 2 requests/second (0.55 s spacing), retries with backoff,
   `Retry-After` honoured, generic browser User-Agent with no personal
   details. Per page: usable text layer (>= 20 non-blank chars) -> shard
   row; otherwise -> OCR queue row. Shards of 500 documents (sorted by
   `(doc_id, page)`) go to `outputs/ar_text/shard_NNNNN.parquet` with
   columns `doc_id, scripcode, year, file_key, isin, symbol, page,
   text_zlib` (zlib level 6), `method=text_layer`, `pdf_sha256, pdf_url,
   fetched_at` (UTC), `published_date, published_at, notebook_version`.
   Queue shards (`page`, `reason=seed_no_text_all_pages|no_text_layer`)
   go to `outputs/ar_ocr_queue/queue_NNNNN.parquet`; a per-batch
   `manifest_NNNNN.parquet` records every outcome (`ok, ocr_queue, no_url,
   http_404, parse_error` are never retried; `fetch_error` is retried next
   run). Re-running skips doc ids already in shards, the queue, or a
   finished manifest. Set `PILOT_DOCS = 500` for a first pilot batch.
3. **OCR notebook (L4 GPU).** Reads the queue (`page = 0` means every page
   of that report), re-downloads only those PDFs (memory only), renders
   queued pages at 200 dpi and OCRs them (PaddleOCR on CUDA when available,
   else RapidOCR; the engine actually used is recorded). Same shard shape
   and folders under `outputs/ar_ocr/`, `method = ocr_<engine>`, resumable
   per page. Same polite limits and block stop rule as the text notebook.
4. **Stop rule (both notebooks).** If more than 20% of the last 200 requests
   fail with 403/429/5xx (armed after 50 requests), the run stops, writes a
   partial batch, drops `outputs/ar_text/BLOCKED.txt` (or `ar_ocr/`), and
   prints why. Never work around a BSE block from that address; wait and
   press Run all again later.
5. **Loader (laptop).**
   `python -m reality_engine.ingestion.ar_colab_loader` rclone-copies both
   shard folders to a temp folder, builds the new store
   `D:/RealityEngine/w4_sources/ar_2010_2020_text.db` by SSD Protocol A
   (fresh `.tmp`, journal off, sorted, indexes after load, `build_run` row,
   `run_id` on every row), deletes the temp shards, and prints the size.
   `--shards-dir PATH` loads a local folder instead (tests, pilots);
   `--keep-shards` keeps the temp pull. See `docs/W4_DATED_SOURCES.md`
   (AR 2010-2020 Colab text store) for the schema.

### Local hand-check before the first Colab run (2026-12-10)

The download+extract path (the loader helpers the notebooks carry) ran
locally on 10 worklist PDFs at 1 request/second, 0 blocked requests:

- 6 mapped reports across 2010-2020 extracted cleanly: 96-100% usable
  pages; symbol/company-name and report year found in the extracted text;
  zlib round-trip exact (e.g. TCS 2019: 255 pages, 252 usable).
- 2 unmapped reports (no symbol/ISIN in the index) extracted cleanly and
  verified against their own covers (`GAJRA BEVEL GEARS LIMITED` 2013,
  `N. R. INTERNATIONAL LIMITED` 2020).
- 2 scanned reports (GOLECHA 2013, BEML 2011 seed) had no usable text
  layer on any page and route to the OCR queue exactly as designed.
- Side findings: 5 dead URLs confirmed 404 (4 of them are T-303's known
  `fetch_error` rows; the notebooks record `http_404` and never retry
  them); the 230 MB Dr Reddy's 2013 report (T-303's over-cap failure)
  downloads and extracts fine under the raised 400 MB cap (extracted in
  18 s locally).

### Time and units

Measured anchors: T-303 read 2,789 reports in about 107 minutes locally
(2.3 s/report including checkpoint writes). This run's 0.55 s spacing on
Colab plus Google-IP download speeds put the text stage at roughly
3-5 s/report: **priority 0 (790 reports, the liquid universe) in about
1 hour of session time**, the full 36,365 in roughly 30-50 session-hours
across resumable Run-alls. The OCR stage (unknown queue size until the
text run lands; T-303's scanned-page rate was about 1.5% of documents,
2-3% of pages) is roughly 3-8 L4 session-hours. Compute units burn per
session-hour at the account's plan rate, so watch the unit meter after
the 500-document pilot (each notebook prints elapsed minutes per shard
batch): within the approved ~60 units, priority 0 lands first by design,
then as much of priority 1 as the units allow. Expected store size:
about 150 KB compressed text per report on T-303's measure, so the full
run is roughly 6-7 GB — total queried stores stay near 110 GB, far under
the 300 GB cap.

## Colab MCP server (laptop, 10 Dec 2026)

T3 gives agents on the laptop Google's Colab MCP server (`colab-mcp`), registered with `t3_mcp_server_update`: `uvx --from git+https://github.com/googlecolab/colab-mcp@b9ab3899e0f1fa493390b1fd6d54aa2e464ecdf1 colab-mcp` (`uv` 0.13.1 installed with `pip install --user uv`; `uvx.exe` in `C:/Users/agarw/AppData/Roaming/Python/Python314/Scripts/`). It lets an agent add, run and read cells of a Colab notebook that is open in a browser tab (Chrome or Edge) signed in to the Antigravity Neo Google account, so agents can run and resume these notebooks without Shivam pressing Run all. It needs a client that refreshes its tool list while running (Claude Code is named by Google; OpenCode and Antigravity are untested). The first start was blocked by Windows Smart App Control; Shivam turned Smart App Control off on 10 Dec.
